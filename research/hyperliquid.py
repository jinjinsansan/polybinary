"""柱1: HyperLiquid オンチェーン分析"""

import logging
import time

import requests

logger = logging.getLogger("polymarket-bot.research.hyperliquid")

HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
BTC_COIN = "BTC"


class HyperLiquidAnalyzer:
    """HyperLiquidのオンチェーンデータからBTC市場の過熱度を分析"""

    def get_btc_onchain_data(self) -> dict:
        """BTC永久先物のオンチェーンデータを取得"""
        # メタデータとアセットコンテキスト
        meta_resp = requests.post(
            HYPERLIQUID_API,
            json={"type": "metaAndAssetCtxs"},
            timeout=10,
        )
        meta_resp.raise_for_status()
        meta_data = meta_resp.json()

        # BTCのインデックスを特定
        universe = meta_data[0]["universe"]
        btc_index = None
        for i, asset in enumerate(universe):
            if asset["name"] == BTC_COIN:
                btc_index = i
                break

        if btc_index is None:
            raise ValueError("BTC not found in HyperLiquid universe")

        asset_ctx = meta_data[1][btc_index]

        # ファンディングレート履歴
        funding_resp = requests.post(
            HYPERLIQUID_API,
            json={
                "type": "fundingHistory",
                "coin": BTC_COIN,
                "startTime": int(time.time() * 1000) - 3600000,  # 直近1時間
            },
            timeout=10,
        )
        funding_resp.raise_for_status()
        funding_data = funding_resp.json()

        # 最新ファンディングレート
        latest_funding = float(funding_data[-1]["fundingRate"]) if funding_data else 0.0

        return {
            "open_interest": float(asset_ctx.get("openInterest", 0)),
            "funding_rate": latest_funding,
            "mark_price": float(asset_ctx.get("markPx", 0)),
            "volume_24h": float(asset_ctx.get("dayNtlVlm", 0)),
        }

    def score(self) -> int:
        """-2 〜 +2 のスコアを返す

        ファンディングレートとOIの偏りから過熱度を判定。
        高ファンディング+高ロングOI → ロング過熱(+2)
        低ファンディング+高ショートOI → ショート過熱(-2)
        """
        try:
            data = self.get_btc_onchain_data()
            funding = data["funding_rate"]

            # ファンディングレートベースのスコアリング
            # 正のファンディング = ロングが多い（ロング過熱）
            # 負のファンディング = ショートが多い（ショート過熱）
            if funding > 0.0001:  # 0.01%以上
                return +2
            elif funding > 0:
                return +1
            elif funding < -0.0001:  # -0.01%以下
                return -2
            elif funding < 0:
                return -1
            else:
                return 0

        except Exception as e:
            logger.error(f"HyperLiquid分析エラー: {e}")
            return 0
