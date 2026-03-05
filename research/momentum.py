"""短期モメンタム分析 - 直近ローソク足の方向確認"""

import logging
import time

import requests

logger = logging.getLogger("polymarket-bot.research.momentum")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
CANDLE_COUNT = 8   # 直近8本を取得して最新5本を判定


class MomentumAnalyzer:
    """直近5本の15分足ローソク足から短期モメンタムを判定

    スコア:
        +1: 陽線3本以上（上昇モメンタム）
        -1: 陰線3本以上（下落モメンタム）
         0: 混在（方向感なし）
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

    def score(self) -> int:
        try:
            candles = self._get_candles_15m()
            if len(candles) < 5:
                logger.warning("モメンタム: ローソク足不足")
                return 0

            recent = candles[-5:]  # 直近5本
            bullish = sum(1 for c in recent if float(c["c"]) > float(c["o"]))
            bearish = sum(1 for c in recent if float(c["c"]) < float(c["o"]))

            if bullish >= 3:
                result = +1
            elif bearish >= 3:
                result = -1
            else:
                result = 0

            logger.info(
                f"短期モメンタム 15m: 陽線{bullish}本 陰線{bearish}本 → {result:+d}"
            )
            return result

        except Exception as e:
            logger.error(f"モメンタム分析エラー: {e}")
            return 0
