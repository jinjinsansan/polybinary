"""MACDダイバージェンス分析 - 15分足でのモメンタム転換検知"""

import logging
import time

import requests

logger = logging.getLogger("polymarket-bot.research.macd_divergence")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
CANDLE_COUNT = 80   # 26本のSlow EMA + スウィング検出に十分な本数
SWING_WINDOW = 3    # ±3本で山/谷を判定


class MACDDivergenceAnalyzer:
    """15分足MACDダイバージェンスでモメンタム転換を検知

    スコア:
        +1: 強気ダイバージェンス（価格が安値更新 → MACD安値切り上げ）→ 上昇転換シグナル
        -1: 弱気ダイバージェンス（価格が高値更新 → MACD高値切り下げ）→ 下落転換シグナル
         0: ダイバージェンスなし
    """

    def _get_candles_15m(self) -> list[dict]:
        now_ms = int(time.time() * 1000)
        ms_per = 15 * 60 * 1000
        resp = requests.post(
            HYPERLIQUID_API,
            json={
                "type": "candleSnapshot",
                "req": {
                    "coin": "BTC",
                    "interval": "15m",
                    "startTime": now_ms - CANDLE_COUNT * ms_per,
                },
            },
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _ema(values: list[float], period: int) -> list[float]:
        k = 2 / (period + 1)
        result = [values[0]]
        for v in values[1:]:
            result.append(v * k + result[-1] * (1 - k))
        return result

    def _calc_macd(self, closes: list[float]) -> list[float]:
        fast = self._ema(closes, MACD_FAST)
        slow = self._ema(closes, MACD_SLOW)
        macd_line = [f - s for f, s in zip(fast, slow)]
        return macd_line

    @staticmethod
    def _find_peaks(values: list[float], window: int = SWING_WINDOW) -> list[int]:
        """局所最大値のインデックスリストを返す"""
        peaks = []
        for i in range(window, len(values) - window):
            if all(values[i] > values[i - j] for j in range(1, window + 1)) and \
               all(values[i] > values[i + j] for j in range(1, window + 1)):
                peaks.append(i)
        return peaks

    @staticmethod
    def _find_troughs(values: list[float], window: int = SWING_WINDOW) -> list[int]:
        """局所最小値のインデックスリストを返す"""
        troughs = []
        for i in range(window, len(values) - window):
            if all(values[i] < values[i - j] for j in range(1, window + 1)) and \
               all(values[i] < values[i + j] for j in range(1, window + 1)):
                troughs.append(i)
        return troughs

    def score(self) -> int:
        try:
            candles = self._get_candles_15m()
            if len(candles) < MACD_SLOW + SWING_WINDOW * 2 + 2:
                logger.warning("MACDダイバージェンス: ローソク足不足")
                return 0

            closes = [float(c["c"]) for c in candles]
            highs  = [float(c["h"]) for c in candles]
            lows   = [float(c["l"]) for c in candles]
            macd   = self._calc_macd(closes)

            # 直近の山を2点取得して弱気ダイバージェンスを確認
            price_peaks = self._find_peaks(highs)
            macd_peaks  = self._find_peaks(macd)
            if len(price_peaks) >= 2 and len(macd_peaks) >= 2:
                p1, p2 = price_peaks[-2], price_peaks[-1]
                m1, m2 = macd_peaks[-2], macd_peaks[-1]
                # 価格は高値更新 / MACDは高値切り下げ → 弱気ダイバージェンス
                if highs[p2] > highs[p1] and macd[m2] < macd[m1]:
                    logger.info(f"MACDダイバージェンス: 弱気 (価格↑ MACD↓) → -1")
                    return -1

            # 直近の谷を2点取得して強気ダイバージェンスを確認
            price_troughs = self._find_troughs(lows)
            macd_troughs  = self._find_troughs(macd)
            if len(price_troughs) >= 2 and len(macd_troughs) >= 2:
                t1, t2 = price_troughs[-2], price_troughs[-1]
                n1, n2 = macd_troughs[-2], macd_troughs[-1]
                # 価格は安値更新 / MACDは安値切り上げ → 強気ダイバージェンス
                if lows[t2] < lows[t1] and macd[n2] > macd[n1]:
                    logger.info(f"MACDダイバージェンス: 強気 (価格↓ MACD↑) → +1")
                    return +1

            logger.info("MACDダイバージェンス: なし → 0")
            return 0

        except Exception as e:
            logger.error(f"MACDダイバージェンス分析エラー: {e}")
            return 0
