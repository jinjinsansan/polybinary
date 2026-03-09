"""時間帯フィルター - 流動性の薄い時間を減点、活発時間をわずかに加点"""

import datetime as dt
import logging

logger = logging.getLogger("polymarket-bot.research.timefilter")


class TimeFilterAnalyzer:
    """
    UTC時間帯でシンプルにスコア。
    - 活発（ロンドン〜NY重なり 12-22 UTC）：+1
    - 薄商い（アジア早朝 0-6 UTC）：-1
    - その他：0
    """

    def score(self) -> int:
        try:
            hour = dt.datetime.utcnow().hour
            if 12 <= hour < 22:
                s = +1
            elif 0 <= hour < 6:
                s = -1
            else:
                s = 0
            logger.info(f"時間帯フィルタ: hour={hour} → {s:+d}")
            return s
        except Exception as e:
            logger.error(f"時間帯フィルタエラー: {e}")
            return 0
