"""Polymarket板インバランス分析

Up/Downトークンの買い板(BID)深さを比較し、需要の偏りをスコア化する。
"""

import logging
from typing import Optional

logger = logging.getLogger("polymarket-bot.research.orderbook")


class OrderbookAnalyzer:
    """Polymarket CLOBの板からインバランスを算出"""

    def __init__(self, client):
        self.client = client  # py_clob_client.ClobClient を想定

    @staticmethod
    def _sum_bids(book, depth: int = 3) -> float:
        if hasattr(book, "bids"):
            bids = book.bids
        elif isinstance(book, dict):
            bids = book.get("bids", [])
        else:
            return 0.0
        total = 0.0
        for bid in bids[:depth]:
            size = getattr(bid, "size", bid.get("size", 0))
            try:
                total += float(size)
            except Exception:
                continue
        return total

    def _get_book(self, token_id: str):
        if self.client is None:
            raise RuntimeError("orderbook client is None")
        return self.client.get_order_book(token_id)

    def score(self, up_token: Optional[str], down_token: Optional[str]) -> int:
        """Up/Downの買い板深さを比較して -1/0/+1 を返す"""
        if not up_token or not down_token:
            return 0
        try:
            up_book = self._get_book(up_token)
            down_book = self._get_book(down_token)

            up_depth = self._sum_bids(up_book)
            down_depth = self._sum_bids(down_book)

            denom = up_depth + down_depth
            if denom <= 0:
                return 0

            imbalance = (up_depth - down_depth) / denom  # -1〜+1

            if imbalance >= 0.25:
                score = +1  # Up買い優勢
            elif imbalance <= -0.25:
                score = -1  # Down買い優勢
            else:
                score = 0

            logger.info(
                f"板インバランス: up={up_depth:.3f} down={down_depth:.3f} → {imbalance:+.2f} => {score:+d}"
            )
            return score
        except Exception as e:
            logger.warning(f"板インバランス計算エラー: {e}")
            return 0
