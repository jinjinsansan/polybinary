"""ローソク構造・連続足・ボラ拡大/収縮から短期構造スコアを算出"""

import logging
import time
from typing import Dict

import requests

logger = logging.getLogger("polymarket-bot.research.structure")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
CANDLE_COUNT = 40  # 15m足を40本(=10時間分)取得


class StructureAnalyzer:
    """短期構造スコア

    主眼: 焼かれやすい状態を逆手に取る
      - 連続陽線/陰線 + 高値圏/安値圏 + ボラ拡大 → 逆方向に振れやすい
      - 大ヒゲ/ヒゲ偏り → 反転示唆

    スコア: -1 / 0 / +1
      +1: 焼かれSELL（陰線続き+安値圏+ボラ拡大）→ CALL優位
      -1: 焼かれBUY（陽線続き+高値圏+ボラ拡大）→ PUT優位
      0 : それ以外
    """

    def _get_candles(self) -> list[dict]:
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
    def _body(c: dict) -> float:
        return float(c["c"]) - float(c["o"])

    @staticmethod
    def _range(c: dict) -> float:
        return float(c["h"]) - float(c["l"])

    @staticmethod
    def _upper_wick(c: dict) -> float:
        return float(c["h"]) - max(float(c["c"]), float(c["o"]))

    @staticmethod
    def _lower_wick(c: dict) -> float:
        return min(float(c["c"]), float(c["o"])) - float(c["l"])

    def _calc_features(self, candles: list[dict]) -> Dict[str, float]:
        recent = candles[-5:]
        bodies = [self._body(c) for c in recent]
        ranges = [self._range(c) for c in recent]
        upper = [self._upper_wick(c) for c in recent]
        lower = [self._lower_wick(c) for c in recent]

        bull_cnt = sum(1 for b in bodies if b > 0)
        bear_cnt = sum(1 for b in bodies if b < 0)
        body_sum = sum(bodies)

        avg_range5 = sum(ranges) / len(ranges)
        prev5 = candles[-10:-5] if len(candles) >= 10 else candles[:0]
        if prev5:
            prev_ranges = [self._range(c) for c in prev5]
            avg_prev5 = sum(prev_ranges) / len(prev_ranges)
        else:
            avg_prev5 = avg_range5

        vol_expansion = avg_range5 > avg_prev5 * 1.2  # ボラ拡大
        vol_contraction = avg_range5 < avg_prev5 * 0.8  # 収縮

        # 価格位置（直近20本の高安に対する位置）
        window = candles[-20:]
        highs = [float(c["h"]) for c in window]
        lows = [float(c["l"]) for c in window]
        last_close = float(recent[-1]["c"])
        high20 = max(highs)
        low20 = min(lows)
        pos_20 = (last_close - low20) / (high20 - low20 + 1e-9)  # 0〜1

        return {
            "bull_cnt": bull_cnt,
            "bear_cnt": bear_cnt,
            "body_sum": body_sum,
            "avg_range5": avg_range5,
            "avg_prev5": avg_prev5,
            "vol_expansion": vol_expansion,
            "vol_contraction": vol_contraction,
            "pos20": pos_20,
            "upper_avg": sum(upper) / len(upper),
            "lower_avg": sum(lower) / len(lower),
        }

    def score(self) -> int:
        try:
            candles = self._get_candles()
            if len(candles) < 10:
                logger.warning("構造: ローソク不足")
                return 0

            f = self._calc_features(candles)

            # 焼かれBUY（陽線連続・高値圏・ボラ拡大）→ PUT優位 → -1
            if (
                f["bull_cnt"] >= 3
                and f["body_sum"] > 0
                and f["pos20"] > 0.7
                and f["vol_expansion"]
            ):
                logger.info(f"構造スコア: -1 (陽線連続/高値圏/ボラ拡大)")
                return -1

            # 焼かれSELL（陰線連続・安値圏・ボラ拡大）→ CALL優位 → +1
            if (
                f["bear_cnt"] >= 3
                and f["body_sum"] < 0
                and f["pos20"] < 0.3
                and f["vol_expansion"]
            ):
                logger.info(f"構造スコア: +1 (陰線連続/安値圏/ボラ拡大)")
                return +1

            # ヒゲリバーサル示唆：上ヒゲ優勢なら下落警戒(-1)、下ヒゲ優勢なら上昇警戒(+1)
            if f["upper_avg"] > f["lower_avg"] * 1.5 and f["pos20"] > 0.6:
                logger.info("構造スコア: -1 (上ヒゲ優勢・高値圏)")
                return -1
            if f["lower_avg"] > f["upper_avg"] * 1.5 and f["pos20"] < 0.4:
                logger.info("構造スコア: +1 (下ヒゲ優勢・安値圏)")
                return +1

            return 0

        except Exception as e:
            logger.error(f"構造分析エラー: {e}")
            return 0
