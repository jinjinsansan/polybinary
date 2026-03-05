"""1-2-3打法ステート管理"""

import json
import logging
from pathlib import Path

logger = logging.getLogger("polymarket-bot.state")


class BettingState:
    """1-2-3打法のステート管理

    シーケンス: $1 → $2 → $3 → リセット

    ルール:
    - ステップ1の後 → 必ずステップ2に進む
    - ステップ2の後:
        - ステップ1が勝ち → ステップ3
        - ステップ1が負け かつ ステップ2も負け → ステップ3
        - ステップ1が負け かつ ステップ2が勝ち → リセット
    - ステップ3完了 → リセット
    """

    def __init__(self, unit_size: float = 1.0, state_file: str = "state.json"):
        self.unit_size = unit_size
        self.state_file = state_file
        self.sequence = [1, 2, 3]  # ユニット倍率
        self.current_step = 0      # 0, 1, 2
        self.results: list[str] = []  # ["W", "L", ...]
        self.session_pnl = 0.0
        self.daily_pnl = 0.0
        self.total_trades = 0
        self.wins = 0
        self.losses = 0
        self.consecutive_losses = 0
        self._load_state()

    def get_bet_size(self) -> float:
        """現在のベットサイズを返す"""
        return self.sequence[self.current_step] * self.unit_size

    def record_result(self, won: bool, payout: float):
        """結果を記録し、次のステップを決定"""
        result = "W" if won else "L"
        self.results.append(result)
        self.total_trades += 1

        bet_size = self.get_bet_size()

        if won:
            self.wins += 1
            profit = payout - bet_size
            self.session_pnl += profit
            self.daily_pnl += profit
            self.consecutive_losses = 0
        else:
            self.losses += 1
            self.session_pnl -= bet_size
            self.daily_pnl -= bet_size
            self.consecutive_losses += 1

        # 次のステップ判定
        if self.current_step == 2:
            # ステップ3完了 → リセット
            self._reset_sequence()
        elif self.current_step == 1:
            # ステップ2完了 → 条件によりステップ3 or リセット
            if len(self.results) >= 2:
                r1, r2 = self.results[-2], self.results[-1]
                if r1 == "W":
                    # ステップ1勝ち → ステップ3へ
                    self.current_step = 2
                elif r1 == "L" and r2 == "L":
                    # 連敗 → ステップ3へ
                    self.current_step = 2
                else:
                    # ステップ1負け + ステップ2勝ち → リセット
                    self._reset_sequence()
            else:
                self.current_step = 2
        else:
            # ステップ1完了 → 必ずステップ2へ
            self.current_step = 1

        self._save_state()
        logger.info(
            f"結果: {result} | PnL: {self.session_pnl:+.2f} | "
            f"次ステップ: {self.current_step + 1} | "
            f"次ベット: ${self.get_bet_size():.2f}"
        )

    def can_trade(self, max_daily_loss: float, max_consecutive_losses: int) -> tuple[bool, str]:
        """取引可能か判定"""
        if self.daily_pnl <= -max_daily_loss:
            return False, f"日次損失上限到達: ${self.daily_pnl:.2f}"
        if self.consecutive_losses >= max_consecutive_losses:
            return False, f"連続負け上限到達: {self.consecutive_losses}連敗"
        return True, ""

    def reset_daily(self):
        """日次リセット"""
        self.daily_pnl = 0.0
        self.consecutive_losses = 0
        self._save_state()

    def _reset_sequence(self):
        self.current_step = 0
        self.results = []

    def record_result_flat(self, won: bool, payout: float):
        """結果を記録（フラットベット用 - ステップ変更なし、常にステップ1固定）"""
        result = "W" if won else "L"
        self.results.append(result)
        self.total_trades += 1

        bet_size = self.get_bet_size()

        if won:
            self.wins += 1
            profit = payout - bet_size
            self.session_pnl += profit
            self.daily_pnl += profit
            self.consecutive_losses = 0
        else:
            self.losses += 1
            self.session_pnl -= bet_size
            self.daily_pnl -= bet_size
            self.consecutive_losses += 1

        # フラットベット: 常にステップ1（リセット）
        self._reset_sequence()

        self._save_state()
        logger.info(
            f"結果(flat): {result} | PnL: {self.session_pnl:+.2f} | "
            f"ベット: ${self.get_bet_size():.2f}"
        )

    def _save_state(self):
        state = {
            "current_step": self.current_step,
            "results": self.results,
            "session_pnl": self.session_pnl,
            "daily_pnl": self.daily_pnl,
            "total_trades": self.total_trades,
            "wins": self.wins,
            "losses": self.losses,
            "consecutive_losses": self.consecutive_losses,
        }
        Path(self.state_file).write_text(json.dumps(state, indent=2))

    def _load_state(self):
        p = Path(self.state_file)
        if p.exists():
            try:
                state = json.loads(p.read_text())
                self.current_step = state.get("current_step", 0)
                self.results = state.get("results", [])
                self.session_pnl = state.get("session_pnl", 0.0)
                self.daily_pnl = state.get("daily_pnl", 0.0)
                self.total_trades = state.get("total_trades", 0)
                self.wins = state.get("wins", 0)
                self.losses = state.get("losses", 0)
                self.consecutive_losses = state.get("consecutive_losses", 0)
                logger.info(f"ステート復元: ステップ{self.current_step + 1}, PnL: {self.session_pnl:+.2f}")
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"ステートファイル破損。初期化します: {e}")

    def get_stats(self) -> dict:
        """現在の統計情報を返す"""
        win_rate = (self.wins / self.total_trades * 100) if self.total_trades > 0 else 0
        return {
            "total_trades": self.total_trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": win_rate,
            "session_pnl": self.session_pnl,
            "daily_pnl": self.daily_pnl,
            "current_step": self.current_step + 1,
            "next_bet_size": self.get_bet_size(),
        }
