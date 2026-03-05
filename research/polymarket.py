"""柱3: Polymarket 参加者動向分析"""

import logging

logger = logging.getLogger("polymarket-bot.research.polymarket")


class PolymarketAnalyzer:
    """Polymarket板情報から参加者の偏りを分析"""

    def __init__(self, clob_client):
        self.client = clob_client

    @staticmethod
    def _entry_size(entry) -> float:
        """OrderSummary オブジェクトまたは dict から size を取得"""
        if hasattr(entry, "size"):
            return float(entry.size)
        return float(entry.get("size", 0))

    @staticmethod
    def _entry_price(entry) -> float:
        """OrderSummary オブジェクトまたは dict から price を取得"""
        if hasattr(entry, "price"):
            return float(entry.price)
        return float(entry.get("price", 0))

    def analyze_market(self, token_id: str) -> dict:
        """対象バイナリーオプション市場を分析"""
        book = self.client.get_order_book(token_id)

        bids = book.bids if hasattr(book, "bids") else book.get("bids", [])
        asks = book.asks if hasattr(book, "asks") else book.get("asks", [])

        # Bid/Ask の厚みを分析
        bid_depth = sum(self._entry_size(b) for b in bids[:10])
        ask_depth = sum(self._entry_size(a) for a in asks[:10])

        total = bid_depth + ask_depth
        imbalance = (bid_depth - ask_depth) / total if total > 0 else 0

        # 中値価格
        if bids and asks:
            mid_price = (self._entry_price(bids[0]) + self._entry_price(asks[0])) / 2
        else:
            mid_price = 0.5

        return {
            "bid_depth": bid_depth,
            "ask_depth": ask_depth,
            "imbalance": imbalance,
            "mid_price": mid_price,
        }

    def score(self, token_id: str) -> int:
        """-2〜+2のスコアを返す

        imbalance > 0 → 買い優勢（ロング示唆）
        imbalance < 0 → 売り優勢（ショート示唆）
        """
        try:
            data = self.analyze_market(token_id)
            imbalance = data["imbalance"]

            logger.info(
                f"PM分析: bid_depth={data['bid_depth']:.2f}, "
                f"ask_depth={data['ask_depth']:.2f}, "
                f"imbalance={imbalance:.3f}"
            )

            if imbalance > 0.3:
                return +2
            elif imbalance > 0.1:
                return +1
            elif imbalance < -0.3:
                return -2
            elif imbalance < -0.1:
                return -1
            return 0

        except Exception as e:
            logger.error(f"Polymarket分析エラー: {e}")
            return 0
