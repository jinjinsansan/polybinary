"""マーケットフォロー/リバースランナー - 2つ前の市場結果を追随(MF)または逆張り(MR)して1-2-3打法

MF (reverse=False): 前回UP → UP でBET（連続パターン追随）
MR (reverse=True):  前回UP → DOWN でBET（反転パターン追随）

5m:
  Scenario C: 偶数スロット(:00, :10, :20, :30, :40, :50) | 10分に1回
  Scenario D: 奇数スロット(:05, :15, :25, :35, :45, :55) | 10分に1回

15m:
  Scenario A: 偶数スロット(:00, :30) | 30分に1回
  Scenario B: 奇数スロット(:15, :45) | 30分に1回
"""

import json
import logging
import time
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

from core.state import BettingState
from engine.executor import OrderExecutor
from engine.money import MoneyManager
from notify.telegram import TelegramNotifier

logger = logging.getLogger("polymarket-bot.mf_runner")

GAMMA_API = "https://gamma-api.polymarket.com"
TRADE_LOG = Path("logs/trades.jsonl")
_log_lock = threading.Lock()


def _log_trade(data: dict):
    """取引をJSONLファイルに記録（スレッドセーフ）"""
    data["timestamp"] = datetime.now(timezone.utc).isoformat()
    with _log_lock:
        with open(TRADE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


class MarketFollowRunner:
    """2つ前のBTC市場結果を追随/逆張りして1-2-3打法で取引（5m/15m対応）"""

    def __init__(
        self,
        label: str,
        slot_parity: int,
        state: BettingState,
        config: dict,
        money: MoneyManager,
        executor: OrderExecutor,
        notifier: TelegramNotifier,
        timeframe: str = "5m",
        reverse: bool = False,
    ):
        self.label = label
        self.slot_parity = slot_parity
        self.state = state
        self.config = config
        self.money = money
        self.executor = executor
        self.notifier = notifier
        self.reverse = reverse
        self._stop = threading.Event()

        # タイムフレーム依存の設定
        self.timeframe = timeframe
        if timeframe == "15m":
            self.slot_interval = 900
            self.prev_offset = 1800
            self.result_timeout = 1200
        else:
            self.slot_interval = 300
            self.prev_offset = 600
            self.result_timeout = 600

        self.slug_prefix = f"btc-updown-{timeframe}"
        self.strategy_label = "MR" if reverse else "MF"

    def stop(self):
        self._stop.set()

    def run(self):
        interval_min = self.slot_interval // 60
        logger.info(
            f"[{self.label}] {self.strategy_label}開始: {self.timeframe}, "
            f"parity={self.slot_parity}, interval={interval_min}min"
        )

        while not self._stop.is_set():
            try:
                target_slot_ts = self._next_target_slot()
                logger.info(f"[{self.label}] 次のスロット待ち...")

                while not self._stop.is_set():
                    remaining = target_slot_ts - time.time()
                    if remaining <= 0:
                        break
                    self._stop.wait(timeout=min(remaining, 10))

                if self._stop.is_set():
                    break

                prev_result = self._get_prev_result(target_slot_ts)
                if prev_result is None:
                    logger.info(f"[{self.label}] 前回結果取得失敗。スキップ")
                    self.notifier.send(f"{self.label} 前回結果取得失敗。スキップ")
                    continue

                market = self._find_target_market(target_slot_ts)
                if not market:
                    logger.info(f"[{self.label}] ターゲット市場なし。スキップ")
                    continue

                self._trading_cycle(market, prev_result)

            except Exception as e:
                logger.error(f"[{self.label}] {self.strategy_label}ループエラー: {e}", exc_info=True)
                self.notifier.notify_error(f"{self.label} {self.strategy_label}エラー: {e}")
                self._stop.wait(timeout=30)

        logger.info(f"[{self.label}] {self.strategy_label}停止完了")

    def _next_target_slot(self) -> float:
        now_ts = int(time.time())
        interval = self.slot_interval
        current_slot = (now_ts // interval) * interval

        for i in range(0, 24):
            ts = current_slot + (i * interval)
            if (ts // interval) % 2 != self.slot_parity:
                continue
            if ts > now_ts:
                dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                logger.info(
                    f"[{self.label}] 次ターゲット: {dt.strftime('%H:%M:%S')} UTC"
                )
                return float(ts)

        return float(now_ts + interval * 2)

    def _get_prev_result(self, target_slot_ts: float) -> str | None:
        target_ts = int(target_slot_ts)
        prev_ts = target_ts - self.prev_offset
        slug = f"{self.slug_prefix}-{prev_ts}"

        logger.info(f"[{self.label}] 2つ前の結果を確認中: {slug}")

        for _ in range(18):
            if self._stop.is_set():
                return None
            result = self.executor.check_result_gamma(slug)
            if result:
                logger.info(f"[{self.label}] 2つ前結果: {result} (slug={slug})")
                return result
            self._stop.wait(timeout=10)

        logger.warning(f"[{self.label}] 2つ前結果タイムアウト: {slug}")
        return None

    def _find_target_market(self, target_slot_ts: float) -> dict | None:
        target_ts = int(target_slot_ts)
        slug = f"{self.slug_prefix}-{target_ts}"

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

            result = {
                "condition_id": market.get("conditionId", ""),
                "up_token": clob_tokens[0],
                "down_token": clob_tokens[1],
                "question": market.get("question", ""),
                "slug": slug,
                "outcomes": outcomes,
            }
            logger.info(f"[{self.label}] 市場発見: {result['question']}")
            return result

        except Exception as e:
            logger.error(f"[{self.label}] 市場検索エラー: {e}")
            return None

    def _trading_cycle(self, market: dict, prev_result: str):
        try:
            can_trade, reason = self.state.can_trade(
                self.config["max_daily_loss"],
                self.config["max_consecutive_losses"],
            )
            if not can_trade:
                logger.warning(f"[{self.label}] 取引停止: {reason}")
                self.notifier.send(f"{self.label} 取引停止: {reason}")
                return

            balance = self.executor.get_balance()
            bet_size = self.state.get_bet_size()

            valid, msg = self.money.validate_bet(bet_size, balance)
            if not valid:
                logger.warning(f"[{self.label}] {msg}")
                self.notifier.send(f"{self.label} ベット不可: {msg}")
                return

            # MF: 前回と同じ方向 / MR: 前回と逆方向
            if self.reverse:
                direction = "Down" if prev_result == "Up" else "Up"
            else:
                direction = prev_result

            bet_token_id = market["up_token"] if direction == "Up" else market["down_token"]

            price = self.executor.get_best_ask(bet_token_id)
            if price is None:
                price = 0.50
                logger.warning(f"[{self.label}] 板取得失敗。デフォルト価格 {price}")
            else:
                logger.info(f"[{self.label}] best ask = {price}")

            try:
                order = self.executor.place_bet(bet_token_id, bet_size, price)
            except Exception as order_err:
                err_msg = str(order_err)
                logger.error(f"[{self.label}] 注文エラー: {err_msg}")
                self.notifier.send(f"{self.label} 注文エラー: {err_msg[:120]}")
                _log_trade({"action": "order_failed", "scenario": self.label, "error": err_msg})
                return

            entry_data = {
                "direction": direction,
                "strategy": self.strategy_label,
                "bet_size": bet_size,
                "step": self.state.current_step + 1,
                "prev_result": prev_result,
                "market": market["question"],
                "market_timeframe": self.timeframe,
                "balance": balance,
            }
            try:
                self.notifier.notify_entry_mf(entry_data, self.label)
            except Exception as notify_err:
                logger.error(f"[{self.label}] エントリー通知エラー: {notify_err}")
            _log_trade({"action": "entry", "scenario": self.label, **entry_data, "order": str(order)})

            resolved = self._wait_for_result(market, timeout_seconds=self.result_timeout)

            if resolved is None:
                logger.warning(f"[{self.label}] タイムアウト。結果不明。")
                self.notifier.send(f"{self.label} タイムアウト。手動確認してください。")
                _log_trade({"action": "timeout", "scenario": self.label, "market": market.get("slug", "")})
                return

            won = resolved == direction
            payout = bet_size * 2 if won else 0
            self.state.record_result(won, payout)

            balance_after = self.executor.get_balance()
            result_data = {
                "won": won,
                "pnl": payout - bet_size if won else -bet_size,
                "session_pnl": self.state.session_pnl,
                "wins": self.state.wins,
                "losses": self.state.losses,
                "next_bet_size": self.state.get_bet_size(),
                "market_timeframe": self.timeframe,
                "balance": balance_after,
            }
            try:
                self.notifier.notify_result_scenario(result_data, self.label)
            except Exception as notify_err:
                logger.error(f"[{self.label}] 結果通知エラー: {notify_err}")
            _log_trade({"action": "result", "scenario": self.label, **result_data, "resolved": resolved})

        except Exception as e:
            logger.error(f"[{self.label}] 取引サイクルエラー: {e}", exc_info=True)
            self.notifier.notify_error(f"{self.label} サイクルエラー: {e}")

    def _wait_for_result(self, market: dict, timeout_seconds: int) -> str | None:
        slug = market.get("slug", "")
        logger.info(f"[{self.label}] 結果待ち (最大{timeout_seconds // 60}分)...")
        deadline = time.time() + timeout_seconds

        while not self._stop.is_set() and time.time() < deadline:
            resolved = self.executor.check_result_gamma(slug)
            if resolved is not None:
                logger.info(f"[{self.label}] 結果確定: {resolved}")
                return resolved
            self._stop.wait(timeout=15)

        if self._stop.is_set():
            logger.info(f"[{self.label}] 結果待ち中に停止シグナル受信")
        return None
