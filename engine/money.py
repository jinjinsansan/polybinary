"""資金管理エンジン"""

import logging

logger = logging.getLogger("polymarket-bot.engine.money")


class MoneyManager:
    """資金管理 - 残高チェック・ポジションサイズ制限"""

    def __init__(self, max_position_usd: float = 10.0):
        self.max_position_usd = max_position_usd

    def validate_bet(self, bet_size: float, balance: float) -> tuple[bool, str]:
        """ベットが実行可能か検証"""
        if bet_size > balance:
            return False, f"残高不足: ${balance:.2f} < ${bet_size:.2f}"
        if bet_size > self.max_position_usd:
            return False, f"最大ポジション超過: ${bet_size:.2f} > ${self.max_position_usd:.2f}"
        return True, ""
