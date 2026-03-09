"""バッチMFランナー - 3マーケット一括BET + MF + 1-2-3打法 + 指値優先/FOK補正

1ターン = 3つの連続5分マーケットに同方向でBET
  - まず指値0.50を試行（2xペイアウト保証）
  - 指値不可 or 未約定 → FOKで成行買い + BET額を自動補正
ターン間隔: 20分
方向決定: 前ターン最後の結果をMF（追随）
ベット額: ターン単位で1-2-3打法（負け→ステップアップ、勝ち→リセット）
ターン判定: 2勝以上=勝ち、1勝以下=負け（中立なし）

BET額補正: 価格pでの実BET額 = multiplier × unit × p/(1-p)
  → 勝ち利益が常に multiplier × unit になることを保証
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

logger = logging.getLogger("polymarket-bot.batch_mf")

GAMMA_API = "https://gamma-api.polymarket.com"
TRADE_LOG = Path("logs/trades.jsonl")
_log_lock = threading.Lock()

# 2026-03-08 00:00:00 UTC - ターンサイクルの基準時刻
REFERENCE_TIME = 1772870400

MIN_LIMIT_TOKENS = 5  # Polymarket最小注文トークン数


def _log_trade(data: dict):
    data["timestamp"] = datetime.now(timezone.utc).isoformat()
    with _log_lock:
        with open(TRADE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


class BatchMFRunner:
    """3マーケット一括BET。MFで方向決定、1-2-3打法、指値優先+FOK補正。"""

    TURN_CYCLE = 1200  # 20分
    MARKETS_PER_TURN = 3
    MARKET_INTERVAL = 300  # 5分
    LIMIT_PRICE = 0.50  # 指値価格
    FILL_WAIT = 120  # 指値約定待ち秒数

    def __init__(
        self,
        config: dict,
        money: MoneyManager,
        executor: OrderExecutor,
        notifier: TelegramNotifier,
        unit_size: float = 1.0,
        offset: int = 0,
        state_file: str = "state_batch_mf.json",
    ):
        self.config = config
        self.money = money
        self.executor = executor
        self.notifier = notifier
        self.unit_size = unit_size
        self.offset = offset
        self.bet_sequence = [1, 2, 3]
        self._stop = threading.Event()
        self.state_file = Path(state_file)

        # ステート
        self.direction = "Up"
        self.step = 0  # 0==$1, 1==$2, 2==$3
        self.prev_turn_won = None
        self.turn_count = 0
        self.stats = {"wins": 0, "losses": 0, "pnl": 0.0, "turns": 0}
        self._load_state()

    def stop(self):
        self._stop.set()

    def run(self):
        logger.info(
            f"BatchMF開始: 方向={self.direction}, step={self.step+1}, "
            f"turns={self.turn_count}, offset={self.offset}s, unit=${self.unit_size}"
        )

        while not self._stop.is_set():
            try:
                turn_start = self._next_turn_start()
                dt = datetime.fromtimestamp(turn_start, tz=timezone.utc)
                logger.info(f"BatchMF: 次ターン {dt.strftime('%H:%M:%S')} UTC")

                while not self._stop.is_set():
                    remaining = turn_start - time.time()
                    if remaining <= 0:
                        break
                    self._stop.wait(timeout=min(remaining, 10))

                if self._stop.is_set():
                    break

                self._execute_turn(turn_start)

            except Exception as e:
                logger.error(f"BatchMF ループエラー: {e}", exc_info=True)
                self.notifier.notify_error(f"BatchMF エラー: {e}")
                self._stop.wait(timeout=30)

        logger.info("BatchMF 停止完了")

    def _next_turn_start(self) -> int:
        now = int(time.time())
        elapsed = now - (REFERENCE_TIME + self.offset)
        if elapsed < 0:
            return REFERENCE_TIME + self.offset
        turns_passed = elapsed // self.TURN_CYCLE
        next_turn = REFERENCE_TIME + self.offset + (turns_passed + 1) * self.TURN_CYCLE
        if elapsed % self.TURN_CYCLE == 0:
            next_turn = now
        return next_turn

    @staticmethod
    def _adjusted_bet(target_profit: float, price: float) -> float:
        """価格pで、勝った時の利益がtarget_profitになるBET額を計算。

        勝ち利益 = bet * (1-p)/p なので、bet = target_profit * p / (1-p)
        """
        if price >= 1.0 or price <= 0.0:
            return target_profit  # フォールバック
        return round(target_profit * price / (1.0 - price), 2)

    def _execute_turn(self, turn_start: int):
        """1ターン: 3マーケットに一括BET → 結果回収 → MF + 1-2-3"""
        bet_multiplier = self.bet_sequence[self.step]
        target_profit_per_market = bet_multiplier * self.unit_size  # 理想的な勝ち利益
        step_label = self.step + 1

        # 残高チェック（最悪ケース: 全FOK@0.53で3マーケット）
        balance = self.executor.get_balance()
        worst_bet = self._adjusted_bet(target_profit_per_market, 0.55)
        total_worst = worst_bet * self.MARKETS_PER_TURN
        valid, msg = self.money.validate_bet(total_worst, balance)
        if not valid:
            logger.warning(f"BatchMF: ベット不可: {msg}")
            self.notifier.send(f"BatchMF ベット不可: {msg}")
            return

        direction = self.direction
        # placed: list of (market, order, actual_price, actual_bet)
        placed = []

        for i in range(self.MARKETS_PER_TURN):
            market_ts = turn_start + i * self.MARKET_INTERVAL
            market = self._find_market(market_ts)
            if market:
                result = self._place_bet(market, direction, target_profit_per_market, i + 1)
                placed.append((market, result))
            else:
                dt = datetime.fromtimestamp(market_ts, tz=timezone.utc)
                logger.info(f"BatchMF: 市場なし {dt.strftime('%H:%M')}")
                placed.append((None, None))

        bet_count = sum(1 for m, r in placed if m and r)
        if bet_count == 0:
            logger.info("BatchMF: 全市場BETなし。スキップ")
            return

        # エントリー通知
        filled_prices = [r["price"] for _, r in placed if r]
        avg_price = sum(filled_prices) / len(filled_prices) if filled_prices else 0.50
        filled_bets = [r["bet"] for _, r in placed if r]
        total_bet = sum(filled_bets)
        entry_msg = (
            f"[BatchMF] ターン{self.turn_count + 1} エントリー\n"
            f"方向: {direction}\n"
            f"ステップ: {step_label}/3\n"
            f"BET: {' + '.join(f'${b:.2f}' for b in filled_bets)}\n"
            f"平均価格: {avg_price:.3f}\n"
            f"残高: ${balance:.2f}"
        )
        self.notifier.send(entry_msg)

        _log_trade({
            "action": "batch_entry",
            "direction": direction,
            "step": step_label,
            "bet_size": target_profit_per_market,
            "bet_count": bet_count,
            "actual_bets": filled_bets,
            "avg_price": round(avg_price, 4),
            "balance": balance,
            "turn": self.turn_count + 1,
        })

        # 全結果回収
        bet_results = []  # (time_label, resolved, won, actual_bet, actual_price)
        last_result = None
        for i, (market, order_info) in enumerate(placed):
            market_ts = turn_start + i * self.MARKET_INTERVAL
            dt = datetime.fromtimestamp(market_ts, tz=timezone.utc)
            time_label = dt.strftime("%H:%M")

            if market and order_info:
                resolved = self._wait_for_result(market, timeout_seconds=600)
                if resolved:
                    last_result = resolved
                    won = resolved == direction
                    bet_results.append((time_label, resolved, won, order_info["bet"], order_info["price"]))
                else:
                    bet_results.append((time_label, "timeout", False, order_info["bet"], order_info["price"]))
            elif market and not order_info:
                bet_results.append((time_label, "order_fail", False, 0, 0))
            else:
                bet_results.append((time_label, "no_market", False, 0, 0))

        # ターン結果集計（実際のBET額と価格ベース）
        wins = 0
        losses_count = 0
        turn_pnl = 0.0
        for _, resolved, won, actual_bet, actual_price in bet_results:
            if resolved in ("no_market", "order_fail", "timeout"):
                continue
            if won:
                wins += 1
                # 勝ち利益 = bet * (1-p)/p
                profit = actual_bet * (1.0 - actual_price) / actual_price if actual_price > 0 else actual_bet
                turn_pnl += profit
            else:
                losses_count += 1
                turn_pnl -= actual_bet

        # ターン判定: 2勝以上=勝ち、1勝以下=負け
        if wins >= 2:
            turn_result = "win"
        else:
            turn_result = "lose"
        turn_won = turn_pnl >= 0

        self.stats["turns"] += 1
        self.stats["wins"] += wins
        self.stats["losses"] += losses_count
        self.stats["pnl"] += turn_pnl

        # MF: 最後の結果で方向決定
        if last_result:
            self.direction = last_result

        # 1-2-3打法（中立なし）
        turn_won_for_step = turn_result == "win"
        if self.step == 0:
            self.step = 1
        elif self.step == 1:
            if self.prev_turn_won is not None and self.prev_turn_won == turn_won_for_step:
                self.step = 2
            else:
                self.step = 0
        else:  # step == 2
            self.step = 0
        self.prev_turn_won = turn_won_for_step

        self.turn_count += 1
        self._save_state()

        # 個別結果テキスト生成
        detail_lines = []
        for time_label, resolved, won, actual_bet, actual_price in bet_results:
            if resolved in ("no_market", "order_fail", "timeout"):
                detail_lines.append(f"  {time_label}: --({resolved})")
            else:
                mark = "o" if won else "x"
                detail_lines.append(f"  {time_label}: {resolved} [{mark}] ${actual_bet:.2f}@{actual_price:.2f}")
        details = "\n".join(detail_lines)

        # ターン結果通知
        balance_after = self.executor.get_balance()
        status = "勝ち" if turn_result == "win" else "負け"
        total_trades = self.stats["wins"] + self.stats["losses"]
        win_rate = self.stats["wins"] / total_trades * 100 if total_trades > 0 else 0
        next_step = self.step + 1
        next_target = self.bet_sequence[self.step] * self.unit_size

        result_msg = (
            f"[BatchMF] ターン{self.turn_count} 結果: {status}\n"
            f"BET: {direction}\n"
            f"{details}\n"
            f"{wins}勝{losses_count}敗/{self.MARKETS_PER_TURN}戦 損益: ${turn_pnl:+.2f}\n"
            f"次: {self.direction} step{next_step} (target${next_target})\n"
            f"通算: {self.stats['wins']}W{self.stats['losses']}L "
            f"({win_rate:.1f}%) ${self.stats['pnl']:+.2f}\n"
            f"残高: ${balance_after:.2f}"
        )
        self.notifier.send(result_msg)

        _log_trade({
            "action": "batch_result",
            "turn": self.turn_count,
            "wins": wins,
            "losses": losses_count,
            "turn_pnl": round(turn_pnl, 2),
            "turn_won": turn_won,
            "direction_next": self.direction,
            "step_next": next_step,
            "total_pnl": round(self.stats["pnl"], 2),
        })

    def _find_market(self, slot_ts: int) -> dict | None:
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

    def _place_bet(self, market: dict, direction: str, target_profit: float, idx: int) -> dict | None:
        """指値0.50を優先、不可/未約定ならFOK+金額補正。

        Returns:
            {"order": order_dict, "price": actual_price, "bet": actual_bet_usd} or None
        """
        bet_token_id = market["up_token"] if direction == "Up" else market["down_token"]
        label = f"Market {idx}"

        # 1. 指値0.50を試行（最低5トークン必要）
        limit_bet = self._adjusted_bet(target_profit, self.LIMIT_PRICE)  # = target_profit (at 0.50)
        limit_tokens = limit_bet / self.LIMIT_PRICE
        can_limit = limit_tokens >= MIN_LIMIT_TOKENS

        if can_limit:
            try:
                order = self.executor.place_limit_bet(bet_token_id, limit_bet, self.LIMIT_PRICE)
                order_id = order.get("orderID", "")
                logger.info(f"[{label}] 指値発注 @ {self.LIMIT_PRICE}: {market['slug']}")

                # 即時約定チェック（API応答に status=matched が含まれる場合）
                if order.get("status", "").lower() == "matched":
                    logger.info(f"[{label}] 指値即時約定 @ {self.LIMIT_PRICE}")
                    return {"order": order, "price": self.LIMIT_PRICE, "bet": limit_bet}

                deadline = time.time() + self.FILL_WAIT
                while not self._stop.is_set() and time.time() < deadline:
                    status = self.executor.check_order_filled(order_id)
                    if status and status.lower() == "matched":
                        logger.info(f"[{label}] 指値約定 @ {self.LIMIT_PRICE}")
                        return {"order": order, "price": self.LIMIT_PRICE, "bet": limit_bet}
                    if status and status.lower() not in ("live", "matched"):
                        logger.warning(f"[{label}] 指値状態異常: {status}")
                        break
                    self._stop.wait(timeout=5)

                # 未約定 → キャンセル
                logger.info(f"[{label}] 指値未約定 → キャンセル → FOKへ")
                self.executor.cancel_order(order_id)

            except Exception as e:
                logger.warning(f"[{label}] 指値エラー: {e} → FOKへ")

        # 2. FOKフォールバック（価格補正付き）
        ask_price = self.executor.get_best_ask(bet_token_id)
        if ask_price is None:
            ask_price = 0.52
            logger.warning(f"[{label}] 板取得失敗。デフォルト価格 {ask_price}")
        else:
            logger.info(f"[{label}] FOK best ask = {ask_price}")

        adjusted_bet = self._adjusted_bet(target_profit, ask_price)
        logger.info(f"[{label}] FOK補正: target${target_profit} → bet${adjusted_bet:.2f} @ {ask_price}")

        try:
            order = self.executor.place_bet(bet_token_id, adjusted_bet, ask_price)
            logger.info(f"[{label}] FOK約定: {market['slug']}")
            return {"order": order, "price": ask_price, "bet": adjusted_bet}
        except Exception as e:
            err_msg = str(e)
            logger.error(f"[{label}] FOK注文エラー: {err_msg}")
            self.notifier.send(f"BatchMF {label} FOKエラー: {err_msg[:120]}")
            _log_trade({"action": "order_failed", "market": market["slug"], "error": err_msg})
            return None

    def _wait_for_result(self, market: dict, timeout_seconds: int) -> str | None:
        slug = market.get("slug", "")
        deadline = time.time() + timeout_seconds

        while not self._stop.is_set() and time.time() < deadline:
            resolved = self.executor.check_result_gamma(slug)
            if resolved is not None:
                logger.info(f"BatchMF: 結果確定 {slug}: {resolved}")
                return resolved
            self._stop.wait(timeout=10)

        return None

    def _save_state(self):
        state = {
            "direction": self.direction,
            "step": self.step,
            "prev_turn_won": self.prev_turn_won,
            "turn_count": self.turn_count,
            "stats": self.stats,
        }
        self.state_file.write_text(json.dumps(state, indent=2))

    def _load_state(self):
        if self.state_file.exists():
            try:
                state = json.loads(self.state_file.read_text())
                self.direction = state.get("direction", "Up")
                self.step = state.get("step", 0)
                self.prev_turn_won = state.get("prev_turn_won")
                self.turn_count = state.get("turn_count", 0)
                self.stats = state.get("stats", self.stats)
                logger.info(
                    f"BatchMF ステート復元: dir={self.direction}, "
                    f"step={self.step+1}, turns={self.turn_count}, stats={self.stats}"
                )
            except Exception as e:
                logger.warning(f"BatchMF ステート破損。初期化: {e}")

    def get_stats(self) -> dict:
        total = self.stats["wins"] + self.stats["losses"]
        win_rate = self.stats["wins"] / total * 100 if total > 0 else 0
        return {
            "total_trades": total,
            "wins": self.stats["wins"],
            "losses": self.stats["losses"],
            "win_rate": win_rate,
            "session_pnl": self.stats["pnl"],
            "turns": self.stats["turns"],
        }
