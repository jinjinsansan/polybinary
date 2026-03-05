"""判断エンジン - 3本柱スコアを統合しエントリー判断を行う"""

import logging

logger = logging.getLogger("polymarket-bot.engine.judge")


class TradingJudge:
    """3本柱リサーチの統合スコアからエントリー方向・タイプを決定"""

    def __init__(self, analyzers: dict):
        self.analyzers = analyzers

    def get_composite_score(self, market_token_id: str) -> dict:
        """3本柱の統合スコアを算出

        Returns:
            {
                "scores": {柱名: スコア},
                "total": 合計スコア (-6〜+6),
                "direction": "LONG" / "SHORT" / "NEUTRAL",
                "strength": 0〜6,
                "trade_type": "順張り" / "逆張り" / "見送り",
                "timeframe": "5m" / "15m",
            }
        """
        scores = {
            "hyperliquid_onchain": self.analyzers["hl"].score(),
            "polymarket_flow": self.analyzers["pm"].score(market_token_id),
            "technical_sr": self.analyzers["tech"].score(),
        }

        total = sum(scores.values())  # -6 〜 +6
        abs_total = abs(total)

        # 方向判定
        if total > 0:
            direction = "LONG"
        elif total < 0:
            direction = "SHORT"
        else:
            direction = "NEUTRAL"

        # トレードタイプ判定
        if abs_total >= 2:
            trade_type = "順張り"
        elif abs_total == 1:
            trade_type = "逆張り"
        else:
            trade_type = "見送り"

        # 時間足選択
        if abs_total >= 4:
            timeframe = "15m"
        else:
            timeframe = "5m"

        result = {
            "scores": scores,
            "total": total,
            "direction": direction,
            "strength": abs_total,
            "trade_type": trade_type,
            "timeframe": timeframe,
        }

        logger.info(
            f"判断結果: total={total}, direction={direction}, "
            f"type={trade_type}, timeframe={timeframe}"
        )
        for name, s in scores.items():
            logger.info(f"  {name}: {s:+d}")

        return result
