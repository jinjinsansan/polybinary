"""マクロトレンド分析 - BTC 4時間足 + 1時間足 EMA20 による大局・中期判断"""

import logging
import time

import requests

logger = logging.getLogger("polymarket-bot.research.macro")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
EMA_PERIOD = 20
BUFFER = 0.0015  # 0.15% 中立ゾーン


class MacroTrendAnalyzer:
    """4h EMA20 + 1h EMA20 の2段トレンド判定

    スコア:
        +2: 4h UP + 1h UP   （強い上昇トレンド）
        +1: 4h UP のみ      （中期上昇・短期中立/弱め）
         0: 両者が相反      （方向感なし）
        -1: 4h DOWN のみ    （中期下落・短期中立/弱め）
        -2: 4h DOWN + 1h DOWN（強い下落トレンド）
    """

    def _get_candles(self, interval: str, count: int) -> list[dict]:
        now_ms = int(time.time() * 1000)
        interval_ms = {"1h": 3600_000, "4h": 14400_000}
        ms = interval_ms[interval]
        resp = requests.post(
            HYPERLIQUID_API,
            json={
                "type": "candleSnapshot",
                "req": {
                    "coin": "BTC",
                    "interval": interval,
                    "startTime": now_ms - count * ms,
                },
            },
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _ema(prices: list[float], period: int) -> float:
        k = 2 / (period + 1)
        ema = prices[0]
        for p in prices[1:]:
            ema = p * k + ema * (1 - k)
        return ema

    def _trend(self, interval: str) -> int:
        """指定時間足のEMA20に対するトレンド方向を返す（+1/0/-1）"""
        candles = self._get_candles(interval, EMA_PERIOD + 5)
        if len(candles) < EMA_PERIOD:
            return 0
        closes = [float(c["c"]) for c in candles]
        ema20 = self._ema(closes, EMA_PERIOD)
        ratio = closes[-1] / ema20
        if ratio > 1 + BUFFER:
            return +1
        elif ratio < 1 - BUFFER:
            return -1
        return 0

    def score(self) -> int:
        try:
            trend_4h = self._trend("4h")
            trend_1h = self._trend("1h")

            # 両足が一致 → ±2、片方のみ → ±1、相反 → 0
            if trend_4h == trend_1h and trend_4h != 0:
                result = trend_4h * 2
            elif trend_4h != 0 and trend_1h == 0:
                result = trend_4h
            elif trend_4h == 0 and trend_1h != 0:
                result = trend_1h
            elif trend_4h != 0 and trend_1h != 0 and trend_4h != trend_1h:
                result = 0  # 相反シグナル → 中立
            else:
                result = 0

            logger.info(
                f"マクロトレンド: 4h={trend_4h:+d} 1h={trend_1h:+d} → {result:+d}"
            )
            return result

        except Exception as e:
            logger.error(f"マクロトレンド分析エラー: {e}")
            return 0
