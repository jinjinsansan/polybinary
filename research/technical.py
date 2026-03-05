"""柱4: BTC テクニカル分析（サポート/レジスタンス）"""

import logging
import time

import numpy as np
import requests

logger = logging.getLogger("polymarket-bot.research.technical")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"


class TechnicalAnalyzer:
    """ピボットポイントからS/Rを算出し、BTC方向を判定"""

    def __init__(self, candle_count: int = 100):
        self.candle_count = candle_count

    def get_candles(self, interval: str) -> list[dict]:
        """HyperLiquidからローソク足を取得"""
        now_ms = int(time.time() * 1000)

        # 間隔に応じて開始時刻を計算
        interval_ms = {
            "5m": 5 * 60 * 1000,
            "15m": 15 * 60 * 1000,
            "1h": 60 * 60 * 1000,
        }
        ms_per_candle = interval_ms.get(interval, 5 * 60 * 1000)
        start_time = now_ms - (self.candle_count * ms_per_candle)

        resp = requests.post(
            HYPERLIQUID_API,
            json={
                "type": "candleSnapshot",
                "req": {
                    "coin": "BTC",
                    "interval": interval,
                    "startTime": start_time,
                },
            },
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()

    def find_support_resistance(self, candles: list[dict]) -> dict:
        """ピボットポイントからS/Rを算出"""
        if not candles:
            raise ValueError("ローソク足データが空です")

        # 最新のローソク足からピボット計算
        last = candles[-1]
        high = float(last["h"])
        low = float(last["l"])
        close = float(last["c"])

        pivot = (high + low + close) / 3
        r1 = 2 * pivot - low
        s1 = 2 * pivot - high
        r2 = pivot + (high - low)
        s2 = pivot - (high - low)

        return {
            "pivot": pivot,
            "resistance": [r1, r2],
            "support": [s1, s2],
            "current_price": close,
        }

    def _score_timeframe(self, interval: str) -> int:
        """単一時間足のスコアを返す"""
        candles = self.get_candles(interval)
        sr = self.find_support_resistance(candles)
        price = sr["current_price"]

        # サポート付近 → 反発期待(ロング)
        # レジスタンス付近 → 反落期待(ショート)
        s1 = sr["support"][0]
        r1 = sr["resistance"][0]

        if price <= s1 * 1.002:
            return +1
        elif price >= r1 * 0.998:
            return -1
        return 0

    def score(self) -> int:
        """-2〜+2のスコアを返す（3つの時間足を総合）"""
        try:
            scores = []
            for tf in ["5m", "15m", "1h"]:
                try:
                    s = self._score_timeframe(tf)
                    scores.append(s)
                    logger.info(f"テクニカル {tf}: {s:+d}")
                except Exception as e:
                    logger.warning(f"テクニカル {tf} エラー: {e}")
                    scores.append(0)

            total = sum(scores)
            if total >= 2:
                return +2
            elif total >= 1:
                return +1
            elif total <= -2:
                return -2
            elif total <= -1:
                return -1
            return 0

        except Exception as e:
            logger.error(f"テクニカル分析エラー: {e}")
            return 0
