"""焼かれパターン専用の単純ジャッジ（GPT会話ルールベース）"""

import logging

logger = logging.getLogger("polymarket-bot.engine.gpt_judge")


class BurnPatternJudge:
    """
    StructureAnalyzer のスコアのみで判定
      score > 0  → LONG (CALL)
      score < 0  → SHORT (PUT)
      score = 0  → NEUTRAL (スキップ)
    他スコアは0で埋めて通知互換を保つ。
    """

    def __init__(self, analyzers: dict):
        self.analyzers = analyzers

    def get_composite_score(self, market: dict) -> dict:
        s_struct = self.analyzers["structure"].score()

        total = s_struct
        if total > 0:
            direction = "LONG"
        elif total < 0:
            direction = "SHORT"
        else:
            direction = "NEUTRAL"

        scores = {
            "macro_trend": 0,
            "macd_divergence": 0,
            "momentum": 0,
            "orderbook": 0,
            "structure": s_struct,
            "time_filter": 0,
        }

        result = {
            "scores": scores,
            "total": total,
            "direction": direction,
            "strength": abs(total),
            "trade_type": "見送り" if direction == "NEUTRAL" else "順張り",
        }

        logger.info(f"焼かれパターン判定: total={total:+d} dir={direction}")
        return result
