"""判断エンジン - 3本柱スコアを統合しエントリー判断を行う"""

import logging

logger = logging.getLogger("polymarket-bot.engine.judge")


class TradingJudge:
    """3本柱リサーチの統合スコアからエントリー方向を決定

    柱1: マクロトレンド（4h + 1h EMA20）  -2 〜 +2
    柱2: MACDダイバージェンス（15m）      -1 〜 +1
    柱3: 短期モメンタム（直近5本 15m）    -1 〜 +1
    合計スコア範囲: -4 〜 +4

    エントリー条件: |score| >= 2
        score >= +2 → LONG（Upベット）
        score <= -2 → SHORT（Downベット）
        |score| < 2 → NEUTRAL（見送り）
    """

    def __init__(self, analyzers: dict):
        self.analyzers = analyzers

    def get_composite_score(self, market_token_id: str) -> dict:
        scores = {
            "macro_trend":      self.analyzers["macro"].score(),
            "macd_divergence":  self.analyzers["macd"].score(),
            "momentum":         self.analyzers["momentum"].score(),
        }

        total = sum(scores.values())
        abs_total = abs(total)

        if total >= 2:
            direction = "LONG"
        elif total <= -2:
            direction = "SHORT"
        else:
            direction = "NEUTRAL"

        trade_type = "見送り" if direction == "NEUTRAL" else "順張り"

        result = {
            "scores": scores,
            "total": total,
            "direction": direction,
            "strength": abs_total,
            "trade_type": trade_type,
        }

        logger.info(
            f"判断結果: total={total}, direction={direction}, type={trade_type}"
        )
        for name, s in scores.items():
            logger.info(f"  {name}: {s:+d}")

        return result
