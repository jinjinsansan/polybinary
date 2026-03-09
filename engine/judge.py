"""判断エンジン - 3本柱スコアを統合しエントリー判断を行う"""

import logging

logger = logging.getLogger("polymarket-bot.engine.judge")


class TradingJudge:
    """3本柱リサーチの統合スコアからエントリー方向を決定

    柱1: マクロトレンド（4h + 1h EMA20 一致時のみ） -1 〜 +1
    柱2: MACDダイバージェンス（15m）                  -1 〜 +1
    柱3: 短期モメンタム（直近5本 15m 実体合計）       -1 〜 +1
    柱4: 板インバランス（Up/Down買い板比較）           -1 〜 +1
    柱5: 構造スコア（連続足・位置・ヒゲ・ボラ拡大）    -1 〜 +1
    柱6: 時間帯フィルタ（UTCセッション活発/薄商い）      -1 〜 +1
    合計スコア範囲: おおよそ -6 〜 +6

    エントリー条件: score≠0
        score > 0 → LONG（Upベット）
        score < 0 → SHORT（Downベット）
        score = 0 → NEUTRAL（見送り）
    """

    def __init__(self, analyzers: dict):
        self.analyzers = analyzers

    def get_composite_score(self, market: dict) -> dict:
        """市場情報を元に全シグナルを計算"""
        up_token = market.get("up_token")
        down_token = market.get("down_token")

        scores = {
            "macro_trend":      self.analyzers["macro"].score(),
            "macd_divergence":  self.analyzers["macd"].score(),
            "momentum":         self.analyzers["momentum"].score(),
            "orderbook":        self.analyzers["orderbook"].score(up_token, down_token),
            "structure":        self.analyzers["structure"].score(),
            "time_filter":      self.analyzers["time_filter"].score(),
        }

        total = sum(scores.values())
        abs_total = abs(total)

        if total > 0:
            direction = "LONG"
        elif total < 0:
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
