"""デュアルMFランナー - CとDが同時BET、CのMF(追随)でDが追随

:10  C → :10-:15 にBET, D → :15-:20 にBET（同じ方向）
:17  :10-:15 結果確定 → 次の方向決定（MF=同方向）
:30  C → :30-:35 にBET, D → :35-:40 にBET（Cの方向に追随）
...

1-2-3は固定ローテーション: $1→$2→$3→$1→$2→$3...（勝敗関係なし）
初回方向: UP固定
slot_parity=1: 奇数10分スロット(:10, :30, :50)のみ使用
"""

import json
import logging
import time
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

from engine.executor import OrderExecutor
from engine.money import MoneyManager
from notify.telegram import TelegramNotifier

logger = logging.getLogger("polymarket-bot.dual_mf")

GAMMA_API = "https://gamma-api.polymarket.com"
TRADE_LOG = Path("logs/trades.jsonl")
_log_lock = threading.Lock()


def _log_trade(data: dict):
    data["timestamp"] = datetime.now(timezone.utc).isoformat()
    with _log_lock:
        with open(TRADE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


class DualMFRunner:
    """CとDを同時にBET。CがMFで方向決定、Dが追随。1-2-3固定ローテーション。"""

    STATE_FILE = Path("state_dual_mf.json")

    def __init__(
        self,
        config: dict,
        money: MoneyManager,
        executor: OrderExecutor,
        notifier: TelegramNotifier,
        unit_size: float = 1.0,
        slot_parity: int = 1,
    ):
        self.config = config
        self.money = money
        self.executor = executor
        self.notifier = notifier
        self.unit_size = unit_size
        self.bet_sequence = [1, 2, 3]
        self.slot_parity = slot_parity
        self._stop = threading.Event()

        # ステート
        self.direction = "Up"  # 初回UP固定
        self.trade_count = 0
        self.stats_c = {"wins": 0, "losses": 0, "pnl": 0.0, "total": 0}
        self.stats_d = {"wins": 0, "losses": 0, "pnl": 0.0, "total": 0}
        self._pending_d_slug = None
        self._pending_d_direction = None
        self._pending_d_bet_size = 0.0
        self._load_state()

    def stop(self):
        self._stop.set()

    def run(self):
        logger.info(
            f"DualMF開始: 初期方向={self.direction}, "
            f"trade_count={self.trade_count}, unit=${self.unit_size}"
        )

        while not self._stop.is_set():
            try:
                target_ts = self._next_slot()
                logger.info("DualMF: 次のスロット待ち...")

                while not self._stop.is_set():
                    remaining = target_ts - time.time()
                    if remaining <= 0:
                        break
                    self._stop.wait(timeout=min(remaining, 10))

                if self._stop.is_set():
                    break

                self._collect_pending_d()
                self._trading_cycle(int(target_ts))

            except Exception as e:
                logger.error(f"DualMF ループエラー: {e}", exc_info=True)
                self.notifier.notify_error(f"DualMF エラー: {e}")
                self._stop.wait(timeout=30)

        logger.info("DualMF 停止完了")

    def _next_slot(self) -> float:
        """次の対象10分スロット（パリティでフィルタ）
        parity=1: :10, :30, :50（奇数）
        """
        now_ts = int(time.time())
        interval = 600  # 10分
        current_slot = (now_ts // interval) * interval

        for i in range(12):
            ts = current_slot + (i * interval)
            slot_index = ts // interval
            if slot_index % 2 != self.slot_parity:
                continue
            if ts > now_ts:
                dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                logger.info(f"DualMF: 次スロット {dt.strftime('%H:%M:%S')} UTC")
                return float(ts)

        return float(now_ts + interval * 2)

    def _find_market(self, slot_ts: int) -> dict | None:
        """指定タイムスタンプの5m市場を検索"""
        slug = f"btc-updown-5m-{slot_ts}"
        try:
            resp = requests.get(
                f"{GAMMA_API}/events",
                params={"slug": slug},
                timeout=10,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            if not data:
                return None
            event = data[0]
            if not event.get("active") or event.get("closed"):
                return None
            market = event["markets"][0]
            clob_tokens = market.get("clobTokenIds", "[]")
            if isinstance(clob_tokens, str):
                clob_tokens = json.loads(clob_tokens)
            outcomes = market.get("outcomes", "[]")
            if isinstance(outcomes, str):
                outcomes = json.loads(outcomes)
            return {
                "condition_id": market.get("conditionId", ""),
                "up_token": clob_tokens[0],
                "down_token": clob_tokens[1],
                "question": market.get("question", ""),
                "slug": slug,
                "outcomes": outcomes,
            }
        except Exception as e:
            logger.error(f"市場検索エラー ({slug}): {e}")
            return None

    def _trading_cycle(self, target_ts: int):
        """1回の取引サイクル: CとDを同時にBET"""
        step_index = self.trade_count % 3
        bet_size = self.bet_sequence[step_index] * self.unit_size
        step_label = step_index + 1

        balance = self.executor.get_balance()
        valid, msg = self.money.validate_bet(bet_size * 2, balance)
        if not valid:
            logger.warning(f"DualMF: ベット不可: {msg}")
            self.notifier.send(f"DualMF ベット不可: {msg}")
            return

        market_c = self._find_market(target_ts)
        market_d = self._find_market(target_ts + 300)

        if not market_c:
            logger.info("DualMF: C市場なし。スキップ")
            return

        direction = self.direction
        logger.info(
            f"DualMF: 方向={direction}, ステップ={step_label}, "
            f"ベット=${bet_size}"
        )

        # === C BET ===
        order_c = self._place_bet("Scenario C", market_c, direction, bet_size)

        # === D BET ===
        order_d = None
        if market_d:
            order_d = self._place_bet("Scenario D", market_d, direction, bet_size)
            self._pending_d_slug = market_d["slug"]
            self._pending_d_direction = direction
            self._pending_d_bet_size = bet_size
        else:
            logger.info("DualMF: D市場なし。Cのみ実行")

        # エントリー通知
        entry_msg = (
            f"[DualMF] エントリー\n"
            f"方向: {direction}\n"
            f"ステップ: {step_label}/3 (${bet_size})\n"
            f"C: {market_c['question']}\n"
        )
        if market_d:
            entry_msg += f"D: {market_d['question']}\n"
        entry_msg += f"残高: ${balance:.2f}"
        self.notifier.send(entry_msg)

        _log_trade({
            "action": "entry", "scenario": "DualMF",
            "direction": direction, "step": step_label,
            "bet_size": bet_size, "balance": balance,
            "market_c": market_c.get("slug", ""),
            "market_d": market_d.get("slug", "") if market_d else "",
        })

        # === Cの結果待ち（MR方向決定に必要）===
        if order_c is None:
            return

        c_result = self._wait_for_result(market_c, timeout_seconds=600)

        if c_result is None:
            logger.warning("DualMF: C結果タイムアウト")
            self.notifier.send("DualMF: C結果タイムアウト")
            self.trade_count += 1
            self._save_state()
            return

        # C結果処理
        won_c = c_result == direction
        pnl_c = bet_size if won_c else -bet_size
        self.stats_c["total"] += 1
        if won_c:
            self.stats_c["wins"] += 1
        else:
            self.stats_c["losses"] += 1
        self.stats_c["pnl"] += pnl_c

        # MF: 次の方向はCの結果に追随
        self.direction = c_result

        self.trade_count += 1
        self._save_state()

        # C結果通知
        balance_after = self.executor.get_balance()
        status_c = "勝ち" if won_c else "負け"
        c_msg = (
            f"[Scenario C 5m MF] 結果: {status_c}\n"
            f"損益: ${pnl_c:+.2f}\n"
            f"C通算: {self.stats_c['wins']}勝{self.stats_c['losses']}敗 "
            f"${self.stats_c['pnl']:+.2f}\n"
            f"次の方向: {self.direction} (MF)\n"
            f"次ステップ: {(self.trade_count % 3) + 1}/3\n"
            f"残高: ${balance_after:.2f}"
        )
        self.notifier.send(c_msg)

        _log_trade({
            "action": "result", "scenario": "Scenario C MF",
            "won": won_c, "pnl": pnl_c,
            "c_wins": self.stats_c["wins"], "c_losses": self.stats_c["losses"],
            "c_pnl": self.stats_c["pnl"], "resolved": c_result,
        })

    def _place_bet(self, label: str, market: dict, direction: str, bet_size: float) -> dict | None:
        bet_token_id = market["up_token"] if direction == "Up" else market["down_token"]

        price = self.executor.get_best_ask(bet_token_id)
        if price is None:
            price = 0.50
            logger.warning(f"[{label}] 板取得失敗。デフォルト価格 {price}")
        else:
            logger.info(f"[{label}] best ask = {price}")

        try:
            order = self.executor.place_bet(bet_token_id, bet_size, price)
            logger.info(f"[{label}] 注文成功")
            return order
        except Exception as e:
            err_msg = str(e)
            logger.error(f"[{label}] 注文エラー: {err_msg}")
            self.notifier.send(f"{label} 注文エラー: {err_msg[:120]}")
            _log_trade({"action": "order_failed", "scenario": label, "error": err_msg})
            return None

    def _collect_pending_d(self):
        """前回のDの結果を回収"""
        if not self._pending_d_slug:
            return

        slug = self._pending_d_slug
        direction = self._pending_d_direction
        bet_size = self._pending_d_bet_size

        result = self.executor.check_result_gamma(slug)
        if result is None:
            for _ in range(6):
                if self._stop.is_set():
                    return
                result = self.executor.check_result_gamma(slug)
                if result:
                    break
                self._stop.wait(timeout=5)

        if result:
            won_d = result == direction
            pnl_d = bet_size if won_d else -bet_size
            self.stats_d["total"] += 1
            if won_d:
                self.stats_d["wins"] += 1
            else:
                self.stats_d["losses"] += 1
            self.stats_d["pnl"] += pnl_d

            status_d = "勝ち" if won_d else "負け"
            d_msg = (
                f"[Scenario D 5m MF] 結果: {status_d}\n"
                f"損益: ${pnl_d:+.2f}\n"
                f"D通算: {self.stats_d['wins']}勝{self.stats_d['losses']}敗 "
                f"${self.stats_d['pnl']:+.2f}"
            )
            self.notifier.send(d_msg)

            _log_trade({
                "action": "result", "scenario": "Scenario D MF",
                "won": won_d, "pnl": pnl_d,
                "d_wins": self.stats_d["wins"], "d_losses": self.stats_d["losses"],
                "d_pnl": self.stats_d["pnl"], "resolved": result,
            })
        else:
            logger.warning(f"DualMF: D結果取得失敗 ({slug})")

        self._pending_d_slug = None
        self._pending_d_direction = None
        self._pending_d_bet_size = 0.0
        self._save_state()

    def _wait_for_result(self, market: dict, timeout_seconds: int) -> str | None:
        slug = market.get("slug", "")
        logger.info(f"DualMF: C結果待ち (最大{timeout_seconds // 60}分)...")
        deadline = time.time() + timeout_seconds

        while not self._stop.is_set() and time.time() < deadline:
            resolved = self.executor.check_result_gamma(slug)
            if resolved is not None:
                logger.info(f"DualMF: C結果確定: {resolved}")
                return resolved
            self._stop.wait(timeout=10)

        return None

    def _save_state(self):
        state = {
            "direction": self.direction,
            "trade_count": self.trade_count,
            "stats_c": self.stats_c,
            "stats_d": self.stats_d,
            "pending_d_slug": self._pending_d_slug,
            "pending_d_direction": self._pending_d_direction,
            "pending_d_bet_size": self._pending_d_bet_size,
        }
        self.STATE_FILE.write_text(json.dumps(state, indent=2))

    def _load_state(self):
        if self.STATE_FILE.exists():
            try:
                state = json.loads(self.STATE_FILE.read_text())
                self.direction = state.get("direction", "Up")
                self.trade_count = state.get("trade_count", 0)
                self.stats_c = state.get("stats_c", self.stats_c)
                self.stats_d = state.get("stats_d", self.stats_d)
                self._pending_d_slug = state.get("pending_d_slug")
                self._pending_d_direction = state.get("pending_d_direction")
                self._pending_d_bet_size = state.get("pending_d_bet_size", 0.0)
                logger.info(
                    f"DualMF ステート復元: direction={self.direction}, "
                    f"trades={self.trade_count}, C={self.stats_c}, D={self.stats_d}"
                )
            except Exception as e:
                logger.warning(f"DualMF ステート破損。初期化: {e}")

    def get_stats(self) -> dict:
        total_trades = self.stats_c["total"] + self.stats_d["total"]
        total_pnl = self.stats_c["pnl"] + self.stats_d["pnl"]
        total_wins = self.stats_c["wins"] + self.stats_d["wins"]
        total_losses = self.stats_c["losses"] + self.stats_d["losses"]
        win_rate = (total_wins / total_trades * 100) if total_trades > 0 else 0
        return {
            "total_trades": total_trades,
            "wins": total_wins,
            "losses": total_losses,
            "win_rate": win_rate,
            "session_pnl": total_pnl,
            "stats_c": self.stats_c,
            "stats_d": self.stats_d,
        }
