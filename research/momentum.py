"""短期モメンタム分析 - 直近ローソク足の方向確認"""

import logging
import time

import requests

logger = logging.getLogger("polymarket-bot.research.momentum")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
CANDLE_COUNT = 12   # 少し余裕をもって取得


class MomentumAnalyzer:
    """直近5本の15分足ローソクから短期モメンタムを判定

    スコア:
        +1: 実体合計が正 & 陽線3本以上
        -1: 実体合計が負 & 陰線3本以上
         0: それ以外
    （ヒゲを無視しないため実体合計を採用）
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
            bodies = [float(c["c"]) - float(c["o"]) for c in recent]
            body_sum = sum(bodies)
            bullish = sum(1 for b in bodies if b > 0)
            bearish = sum(1 for b in bodies if b < 0)

            if body_sum > 0 and bullish >= 3:
                result = +1
            elif body_sum < 0 and bearish >= 3:
                result = -1
            else:
                result = 0

            logger.info(
                f"短期モメンタム 15m: 実体合計={body_sum:+.2f} 陽線{bullish}本 陰線{bearish}本 → {result:+d}"
            )
            return result

        except Exception as e:
            logger.error(f"モメンタム分析エラー: {e}")
            return 0
