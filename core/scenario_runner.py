"""シナリオランナー - 各シナリオのメインループ

スレッドとして実行され、sleep → 市場検索 → リサーチ → BET → 結果待ち → ステート更新
を繰り返す。
"""

import json
import logging
import time
import threading
from datetime import datetime, timezone
from pathlib import Path

from core.scheduler import next_slot_timestamp
from core.state import BettingState
from engine.executor import OrderExecutor
from engine.judge import TradingJudge
from engine.money import MoneyManager
from notify.telegram import TelegramNotifier

logger = logging.getLogger("polymarket-bot.runner")

TRADE_LOG = Path("logs/trades.jsonl")
_log_lock = threading.Lock()


def _log_trade(data: dict):
    """取引をJSONLファイルに記録（スレッドセーフ）"""
    data["timestamp"] = datetime.now(timezone.utc).isoformat()
    with _log_lock:
        with open(TRADE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


class ScenarioRunner:
    """1つのシナリオの取引ループを実行する。"""

    def __init__(
        self,
        label: str,
        slot_minutes: list[int],
        trade_type: str,
        use_martingale: bool,
        state: BettingState,
        config: dict,
        judge: TradingJudge,
        money: MoneyManager,
        executor: OrderExecutor,
        notifier: TelegramNotifier,
        market_timeframe: str = "15m",
        result_timeout_minutes: int = 30,
    ):
        self.label = label
        self.slot_minutes = slot_minutes
        self.trade_type = trade_type
        self.use_martingale = use_martingale
        self.state = state
        self.config = config
        self.judge = judge
        self.money = money
        self.executor = executor
        self.notifier = notifier
        self.market_timeframe = market_timeframe
        self.result_timeout_minutes = result_timeout_minutes
        self._stop = threading.Event()

    def stop(self):
        """ループを停止"""
        self._stop.set()

    def run(self):
        """メインループ（スレッドのターゲット関数）"""
        logger.info(
            f"[{self.label}] 開始: slots={self.slot_minutes}, "
            f"type={self.trade_type}, martingale={self.use_martingale}"
        )

        while not self._stop.is_set():
            try:
                # 次のスロットまで待機（10秒ごとに停止イベントを確認）
                target_ts = next_slot_timestamp(self.slot_minutes)
                logger.info(f"[{self.label}] 次のスロット待ち...")

                while not self._stop.is_set():
                    remaining = target_ts - time.time()
                    if remaining <= 0:
                        break
                    self._stop.wait(timeout=min(remaining, 10))

                if self._stop.is_set():
                    break

                self._trading_cycle()

            except Exception as e:
                logger.error(f"[{self.label}] ループエラー: {e}", exc_info=True)
                self.notifier.notify_error(f"{self.label} ループエラー: {e}")
                # エラー後30秒待ってリトライ（停止イベントも監視）
                self._stop.wait(timeout=30)

        logger.info(f"[{self.label}] 停止完了")

    def _trading_cycle(self):
        """1回の取引サイクル"""
        try:
            # 0. 取引可能チェック
            can_trade, reason = self.state.can_trade(
                self.config["max_daily_loss"],
                self.config["max_consecutive_losses"],
            )
            if not can_trade:
                logger.warning(f"[{self.label}] 取引停止: {reason}")
                self.notifier.send(f"{self.label} 取引停止: {reason}")
                return

            # 1. 市場を先に検索（token_id を取得してからリサーチに使う）
            logger.info(f"[{self.label}] 市場検索中...")
            market = self.executor.find_active_btc_binary(timeframe=self.market_timeframe)
            if not market:
                logger.info(f"[{self.label}] アクティブなBTC {self.market_timeframe}市場なし。スキップ。")
                return

            # 2. リサーチ前に残高取得（通知に使う）
            balance = self.executor.get_balance()

            # 3. 2本柱リサーチ
            logger.info(f"[{self.label}] 2本柱リサーチ開始...")
            result = self.judge.get_composite_score(market["up_token"])

            # 4. |score|<2 は見送り（エントリー条件: |score|≥2）
            if result["direction"] == "NEUTRAL":
                logger.info(f"[{self.label}] score={result['total']} → シグナル不足・見送り")
                self.notifier.notify_skip(result, self.label, balance)
                return

            direction = result["direction"]  # LONG or SHORT

            # 5. ベットサイズ決定
            bet_size = self.state.get_bet_size()

            # 6. 残高・ポジションチェック（キャッシュ値を再利用）
            valid, msg = self.money.validate_bet(bet_size, balance)
            if not valid:
                logger.warning(f"[{self.label}] {msg}")
                self.notifier.send(f"{self.label} ベット不可: {msg}")
                return

            # 6. トークン選択（Up or Down）
            if self.trade_type == "順張り":
                bet_token_id = market["up_token"] if direction == "LONG" else market["down_token"]
                bet_direction = "Up" if direction == "LONG" else "Down"
            else:  # 逆張り
                bet_token_id = market["down_token"] if direction == "LONG" else market["up_token"]
                bet_direction = "Down" if direction == "LONG" else "Up"

            # 7. 板の最良売り価格を取得
            price = self.executor.get_best_ask(bet_token_id)
            if price is None:
                price = 0.50
                logger.warning(f"[{self.label}] 板取得失敗。デフォルト価格 {price} で注文")
            else:
                logger.info(f"[{self.label}] best ask = {price}")

            # 8. 注文実行
            try:
                order = self.executor.place_bet(bet_token_id, bet_size, price)
            except Exception as order_err:
                err_msg = str(order_err)
                logger.error(f"[{self.label}] 注文エラー: {err_msg}")
                self.notifier.send(f"{self.label} 注文エラー: {err_msg[:120]}")
                _log_trade({"action": "order_failed", "scenario": self.label, "error": err_msg})
                return

            # 9. エントリーログ（通知失敗でもサイクルを継続する）
            entry_data = {
                "direction": bet_direction,
                "trade_type": self.trade_type,
                "bet_size": bet_size,
                "step": self.state.current_step + 1,
                "scores": result["scores"],
                "total_score": result["total"],
                "market": market["question"],
                "market_timeframe": self.market_timeframe,
                "balance": balance,
            }
            try:
                self.notifier.notify_entry_scenario(entry_data, self.label)
            except Exception as notify_err:
                logger.error(f"[{self.label}] エントリー通知エラー: {notify_err}")
            _log_trade({"action": "entry", "scenario": self.label, **entry_data, "order": str(order)})

            # 10. 結果待ち（停止イベントに応答）
            resolved = self._wait_for_result(market, timeout_seconds=self.result_timeout_minutes * 60)

            if resolved is None:
                logger.warning(f"[{self.label}] タイムアウト。結果不明。")
                self.notifier.send(f"{self.label} タイムアウト。手動確認してください。")
                _log_trade({"action": "timeout", "scenario": self.label, "market": market.get("slug", "")})
                return

            # 11. 結果処理
            won = resolved == bet_direction
            payout = bet_size * 2 if won else 0

            if self.use_martingale:
                self.state.record_result(won, payout)
            else:
                self.state.record_result_flat(won, payout)

            # 12. 結果通知（残高を再取得して反映）
            balance_after = self.executor.get_balance()
            result_data = {
                "won": won,
                "pnl": payout - bet_size if won else -bet_size,
                "session_pnl": self.state.session_pnl,
                "wins": self.state.wins,
                "losses": self.state.losses,
                "next_bet_size": self.state.get_bet_size(),
                "market_timeframe": self.market_timeframe,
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
        """市場の解決を待つ。停止イベントにも応答する（15秒ポーリング）"""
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
