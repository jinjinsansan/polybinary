"""Streak3Runner - 5分BTC Mean Reversion (逆張り)

2連続同方向を検出 → 次の利用可能マーケットで逆張りBET
1-2-3打法: 同結果連続→ステップアップ、異なる結果→リセット、step3後→リセット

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

logger = logging.getLogger("polymarket-bot.streak3")

GAMMA_API = "https://gamma-api.polymarket.com"
TRADE_LOG = Path("logs/trades.jsonl")
_log_lock = threading.Lock()

MIN_LIMIT_TOKENS = 5
STREAK_THRESHOLD = 2  # N連続で逆張り


def _log_trade(data: dict):
    data["timestamp"] = datetime.now(timezone.utc).isoformat()
    with _log_lock:
        with open(TRADE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


class Streak3Runner:
    """2連続検出 → 逆張り Mean Reversion + 1-2-3打法"""

    POLL_INTERVAL = 30  # 結果ポーリング間隔(秒)
    SLOT_INTERVAL = 300  # 5分
    LIMIT_PRICE = 0.50
    FILL_WAIT = 120  # 指値約定待ち秒数

    def __init__(
        self,
        config: dict,
        money: MoneyManager,
        executor: OrderExecutor,
        notifier: TelegramNotifier,
        unit_size: float = 1.0,
        offset: int = 0,  # 0=偶数スロット, 300=奇数スロット
        state_file: str = "state_streak3.json",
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

        # Results cache: {slot_ts: "Up"/"Down"}
        self._results_cache: dict[int, str] = {}

        # State
        self.step = 0  # 0==$1, 1==$2, 2==$3
        self.prev_won = None
        self.turn_count = 0
        self.stats = {"wins": 0, "losses": 0, "pnl": 0.0, "turns": 0}
        self.last_bet_slot = 0
        self._pending_bet = None
        self._load_state()

    def stop(self):
        self._stop.set()

    def run(self):
        logger.info(
            f"Streak3開始: step={self.step+1}, turns={self.turn_count}, "
            f"offset={self.offset}s, unit=${self.unit_size}"
        )

        while not self._stop.is_set():
            try:
                # 1. Pending bet → check result
                if self._pending_bet:
                    self._check_pending_result()
                    self._stop.wait(timeout=self.POLL_INTERVAL)
                    continue

                # 2. Poll recent results
                self._update_results_cache()
                results = sorted(self._results_cache.items())
                if not results:
                    self._stop.wait(timeout=self.POLL_INTERVAL)
                    continue

                # 3. Detect streak
                streak_dir, streak_count, last_slot = self._detect_streak(results)

                if streak_count >= STREAK_THRESHOLD and streak_dir:
                    bet_dir = "Down" if streak_dir == "Up" else "Up"
                    market, slot_ts = self._find_next_bettable_market(last_slot)

                    if market and slot_ts != self.last_bet_slot:
                        self._execute_bet(market, slot_ts, bet_dir, streak_dir, streak_count)

                self._stop.wait(timeout=self.POLL_INTERVAL)

            except Exception as e:
                logger.error(f"Streak3 ループエラー: {e}", exc_info=True)
                self.notifier.notify_error(f"Streak3 エラー: {e}")
                self._stop.wait(timeout=30)

        logger.info("Streak3 停止完了")

    # ------------------------------------------------------------------
    # Results polling & streak detection
    # ------------------------------------------------------------------

    def _update_results_cache(self):
        """直近スロットの結果をキャッシュに取り込む（キャッシュ済みはスキップ）"""
        now = int(time.time())
        current_slot = (now // self.SLOT_INTERVAL) * self.SLOT_INTERVAL

        for i in range(12, 0, -1):
            slot_ts = current_slot - i * self.SLOT_INTERVAL
            if slot_ts in self._results_cache:
                continue
            slug = f"btc-updown-5m-{slot_ts}"
            result = self.executor.check_result_gamma(slug)
            if result:
                self._results_cache[slot_ts] = result

        # Keep cache bounded (last 30 slots)
        if len(self._results_cache) > 30:
            sorted_keys = sorted(self._results_cache.keys())
            for k in sorted_keys[:-30]:
                del self._results_cache[k]

    def _detect_streak(self, results: list) -> tuple:
        """最新から連続同方向のストリークを検出。

        Returns: (direction, count, last_resolved_slot_ts)
        """
        if not results:
            return None, 0, 0

        latest_dir = results[-1][1]
        count = 0
        for _, result in reversed(results):
            if result == latest_dir:
                count += 1
            else:
                break

        return latest_dir, count, results[-1][0]

    # ------------------------------------------------------------------
    # Market finding
    # ------------------------------------------------------------------

    def _slot_matches_parity(self, slot_ts: int) -> bool:
        """このスロットが自分のオフセットに対応するか"""
        slot_index = slot_ts // self.SLOT_INTERVAL
        if self.offset == 0:
            return slot_index % 2 == 0
        else:
            return slot_index % 2 == 1

    def _find_next_bettable_market(self, after_slot: int) -> tuple:
        """after_slotの3スロット後（=5番目）でアクティブかつパリティに合うマーケットを探す。

        1:Up 2:Up 3:不明 4:不明 5:ここでBET
        after_slot=スロット2 → target=スロット5 (after_slot + 900)
        """
        target_slot = after_slot + 3 * self.SLOT_INTERVAL  # 3スロット先

        # target_slotからパリティに合うスロットを探す（最大3スロット先まで）
        for i in range(0, 4):
            slot_ts = target_slot + i * self.SLOT_INTERVAL
            if not self._slot_matches_parity(slot_ts):
                continue

            market = self._find_market(slot_ts)
            if market:
                return market, slot_ts

        return None, 0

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

    # ------------------------------------------------------------------
    # Bet execution
    # ------------------------------------------------------------------

    @staticmethod
    def _adjusted_bet(target_profit: float, price: float) -> float:
        """価格pで勝った時の利益がtarget_profitになるBET額を計算。"""
        if price >= 1.0 or price <= 0.0:
            return target_profit
        return round(target_profit * price / (1.0 - price), 2)

    def _execute_bet(self, market: dict, slot_ts: int, bet_dir: str,
                     streak_dir: str, streak_count: int):
        """BETを実行し、pending状態にする"""
        bet_multiplier = self.bet_sequence[self.step]
        target_profit = bet_multiplier * self.unit_size
        step_label = self.step + 1

        # Balance check
        balance = self.executor.get_balance()
        worst_bet = self._adjusted_bet(target_profit, 0.55)
        valid, msg = self.money.validate_bet(worst_bet, balance)
        if not valid:
            logger.warning(f"Streak3: ベット不可: {msg}")
            self.notifier.send(f"Streak3 ベット不可: {msg}")
            return

        order_info = self._place_bet(market, bet_dir, target_profit)
        if not order_info:
            return

        self.last_bet_slot = slot_ts
        self._pending_bet = {
            "slot_ts": slot_ts,
            "direction": bet_dir,
            "market": market,
            "order_info": order_info,
            "streak_dir": streak_dir,
            "streak_count": streak_count,
            "placed_at": time.time(),
        }
        self._save_state()

        dt = datetime.fromtimestamp(slot_ts, tz=timezone.utc)
        entry_msg = (
            f"[Streak3] エントリー\n"
            f"{streak_dir}x{streak_count}連続 → {bet_dir}逆張り\n"
            f"スロット: {dt.strftime('%H:%M')} UTC\n"
            f"ステップ: {step_label}/3\n"
            f"BET: ${order_info['bet']:.2f} @ {order_info['price']:.2f}\n"
            f"残高: ${balance:.2f}"
        )
        self.notifier.send(entry_msg)

        _log_trade({
            "action": "streak3_entry",
            "direction": bet_dir,
            "streak_dir": streak_dir,
            "streak_count": streak_count,
            "step": step_label,
            "bet": order_info["bet"],
            "price": order_info["price"],
            "slot": slot_ts,
            "balance": balance,
            "turn": self.turn_count + 1,
        })

    def _place_bet(self, market: dict, direction: str, target_profit: float) -> dict | None:
        """指値0.50を優先、不可/未約定ならFOK+金額補正。"""
        bet_token_id = market["up_token"] if direction == "Up" else market["down_token"]

        # 1. 指値0.50を試行
        limit_bet = self._adjusted_bet(target_profit, self.LIMIT_PRICE)
        limit_tokens = limit_bet / self.LIMIT_PRICE
        can_limit = limit_tokens >= MIN_LIMIT_TOKENS

        if can_limit:
            try:
                order = self.executor.place_limit_bet(bet_token_id, limit_bet, self.LIMIT_PRICE)
                order_id = order.get("orderID", "")
                logger.info(f"[Streak3] 指値発注 @ {self.LIMIT_PRICE}: {market['slug']}")

                if order.get("status", "").lower() == "matched":
                    logger.info(f"[Streak3] 指値即時約定 @ {self.LIMIT_PRICE}")
                    return {"order": order, "price": self.LIMIT_PRICE, "bet": limit_bet}

                deadline = time.time() + self.FILL_WAIT
                while not self._stop.is_set() and time.time() < deadline:
                    status = self.executor.check_order_filled(order_id)
                    if status and status.lower() == "matched":
                        logger.info(f"[Streak3] 指値約定 @ {self.LIMIT_PRICE}")
                        return {"order": order, "price": self.LIMIT_PRICE, "bet": limit_bet}
                    if status and status.lower() not in ("live", "matched"):
                        logger.warning(f"[Streak3] 指値状態異常: {status}")
                        break
                    self._stop.wait(timeout=5)

                logger.info("[Streak3] 指値未約定 → キャンセル → FOKへ")
                self.executor.cancel_order(order_id)

            except Exception as e:
                logger.warning(f"[Streak3] 指値エラー: {e} → FOKへ")

        # 2. FOKフォールバック
        ask_price = self.executor.get_best_ask(bet_token_id)
        if ask_price is None:
            ask_price = 0.52
            logger.warning(f"[Streak3] 板取得失敗。デフォルト価格 {ask_price}")
        else:
            logger.info(f"[Streak3] FOK best ask = {ask_price}")

        adjusted_bet = self._adjusted_bet(target_profit, ask_price)
        logger.info(f"[Streak3] FOK補正: target${target_profit} → bet${adjusted_bet:.2f} @ {ask_price}")

        try:
            order = self.executor.place_bet(bet_token_id, adjusted_bet, ask_price)
            logger.info(f"[Streak3] FOK約定: {market['slug']}")
            return {"order": order, "price": ask_price, "bet": adjusted_bet}
        except Exception as e:
            err_msg = str(e)
            logger.error(f"[Streak3] FOK注文エラー: {err_msg}")
            self.notifier.send(f"Streak3 FOKエラー: {err_msg[:120]}")
            _log_trade({"action": "streak3_order_failed", "market": market["slug"], "error": err_msg})
            return None

    # ------------------------------------------------------------------
    # Result checking
    # ------------------------------------------------------------------

    def _check_pending_result(self):
        """保留中BETの結果を確認"""
        if not self._pending_bet:
            return

        slug = self._pending_bet["market"]["slug"]
        resolved = self.executor.check_result_gamma(slug)

        if resolved is None:
            # Timeout after 20 min from bet placement
            elapsed = time.time() - self._pending_bet.get("placed_at", time.time())
            if elapsed > 1200:
                logger.warning(f"Streak3: 結果タイムアウト {slug}")
                self.notifier.send(f"[Streak3] 結果タイムアウト: {slug}")
                self._pending_bet = None
            return

        bet_dir = self._pending_bet["direction"]
        order_info = self._pending_bet["order_info"]
        streak_dir = self._pending_bet["streak_dir"]
        streak_count = self._pending_bet["streak_count"]
        won = resolved == bet_dir

        # Add result to cache
        slot_ts = self._pending_bet["slot_ts"]
        self._results_cache[slot_ts] = resolved

        # PnL calculation
        actual_bet = order_info["bet"]
        actual_price = order_info["price"]
        if won:
            pnl_val = actual_bet * (1.0 - actual_price) / actual_price if actual_price > 0 else actual_bet
            self.stats["wins"] += 1
        else:
            pnl_val = -actual_bet
            self.stats["losses"] += 1
        self.stats["pnl"] += pnl_val
        self.stats["turns"] += 1

        # 1-2-3 step logic
        if self.step == 0:
            self.step = 1
        elif self.step == 1:
            if self.prev_won is not None and self.prev_won == won:
                self.step = 2
            else:
                self.step = 0
        else:  # step == 2
            self.step = 0
        self.prev_won = won

        self.turn_count += 1
        self._pending_bet = None
        self._save_state()

        # Notification
        balance = self.executor.get_balance()
        total = self.stats["wins"] + self.stats["losses"]
        win_rate = self.stats["wins"] / total * 100 if total > 0 else 0
        next_step = self.step + 1
        next_target = self.bet_sequence[self.step] * self.unit_size
        mark = "o" if won else "x"

        result_msg = (
            f"[Streak3] 結果: {'勝ち' if won else '負け'} [{mark}]\n"
            f"{streak_dir}x{streak_count}連 → {bet_dir}逆張り → 結果:{resolved}\n"
            f"BET: ${actual_bet:.2f} @ {actual_price:.2f} 損益: ${pnl_val:+.2f}\n"
            f"次: step{next_step} (target${next_target})\n"
            f"通算: {self.stats['wins']}W{self.stats['losses']}L "
            f"({win_rate:.1f}%) ${self.stats['pnl']:+.2f}\n"
            f"残高: ${balance:.2f}"
        )
        self.notifier.send(result_msg)

        _log_trade({
            "action": "streak3_result",
            "turn": self.turn_count,
            "direction": bet_dir,
            "streak_dir": streak_dir,
            "streak_count": streak_count,
            "result": resolved,
            "won": won,
            "bet": actual_bet,
            "price": actual_price,
            "pnl": round(pnl_val, 2),
            "step_next": next_step,
            "total_pnl": round(self.stats["pnl"], 2),
        })

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------

    def _save_state(self):
        state = {
            "step": self.step,
            "prev_won": self.prev_won,
            "turn_count": self.turn_count,
            "last_bet_slot": self.last_bet_slot,
            "stats": self.stats,
        }
        self.state_file.write_text(json.dumps(state, indent=2))

    def _load_state(self):
        if self.state_file.exists():
            try:
                state = json.loads(self.state_file.read_text())
                self.step = state.get("step", 0)
                self.prev_won = state.get("prev_won")
                self.turn_count = state.get("turn_count", 0)
                self.last_bet_slot = state.get("last_bet_slot", 0)
                self.stats = state.get("stats", self.stats)
                logger.info(
                    f"Streak3 ステート復元: step={self.step+1}, "
                    f"turns={self.turn_count}, stats={self.stats}"
                )
            except Exception as e:
                logger.warning(f"Streak3 ステート破損。初期化: {e}")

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
