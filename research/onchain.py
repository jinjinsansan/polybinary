"""柱4: オンチェーン資金フロー分析 - 複数取引所からリアルタイム収集

Binance/Bybit/OKX の3取引所 + DeFiLlama から無料でデータ収集。
BTC 15分バイナリーオプションのエントリー判断に使用。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import ccxt
import requests

logger = logging.getLogger("polymarket-bot.research.onchain")


@dataclass
class BTCFlowData:
    """BTCの資金フローデータ"""
    oi_total: float = 0.0
    oi_by_exchange: dict = field(default_factory=dict)
    oi_change_pct: float = 0.0
    funding_rates: dict = field(default_factory=dict)
    avg_funding: float = 0.0
    long_short_ratio: float | None = None
    taker_buy_ratio: float | None = None
    stablecoin_supply: float = 0.0
    stablecoin_change_pct: float = 0.0


class OnchainFlowAnalyzer:
    """4取引所のオンチェーンデータからBTC資金フローを分析。

    score() メソッドで -2 ~ +2 のスコアを返す（既存3本柱と同一インターフェース）。
    """

    def __init__(self):
        self._exchanges: dict = {}
        self._prev_oi: float = 0.0
        self._prev_stablecoin: float = 0.0
        self._last_data: BTCFlowData | None = None

        for name, cls in [("binance", ccxt.binance), ("bybit", ccxt.bybit), ("okx", ccxt.okx)]:
            try:
                self._exchanges[name] = cls({"options": {"defaultType": "swap"}})
            except Exception as e:
                logger.warning(f"{name} 初期化失敗: {e}")

    def collect(self) -> BTCFlowData:
        """BTCの全オンチェーンデータを収集（エントリー前に呼ぶ）"""
        data = BTCFlowData()
        sym = "BTC/USDT:USDT"

        # OI（各取引所）
        for name, ex in self._exchanges.items():
            try:
                if not ex.markets:
                    ex.load_markets()
                oi = ex.fetch_open_interest(sym)
                if oi and oi.get("openInterestValue"):
                    data.oi_by_exchange[name] = float(oi["openInterestValue"])
            except Exception as e:
                logger.debug(f"OI取得失敗 {name}: {e}")

        data.oi_total = sum(data.oi_by_exchange.values())

        if self._prev_oi > 0 and data.oi_total > 0:
            data.oi_change_pct = (data.oi_total / self._prev_oi - 1) * 100
        self._prev_oi = data.oi_total

        # ファンディングレート（各取引所）
        for name, ex in self._exchanges.items():
            try:
                fr = ex.fetch_funding_rate(sym)
                if fr and fr.get("fundingRate") is not None:
                    data.funding_rates[name] = float(fr["fundingRate"])
            except Exception as e:
                logger.debug(f"FR取得失敗 {name}: {e}")

        if data.funding_rates:
            data.avg_funding = sum(data.funding_rates.values()) / len(data.funding_rates)

        # ロング/ショート比率（Binance）
        try:
            resp = requests.get(
                "https://fapi.binance.com/futures/data/globalLongShortAccountRatio",
                params={"symbol": "BTCUSDT", "period": "5m", "limit": 1},
                timeout=10,
            )
            if resp.status_code == 200 and resp.json():
                data.long_short_ratio = float(resp.json()[0]["longShortRatio"])
        except Exception as e:
            logger.debug(f"L/S比率取得失敗: {e}")

        # テイカー買い/売り比率（Binance）
        try:
            resp = requests.get(
                "https://fapi.binance.com/futures/data/takerlongshortRatio",
                params={"symbol": "BTCUSDT", "period": "5m", "limit": 1},
                timeout=10,
            )
            if resp.status_code == 200 and resp.json():
                data.taker_buy_ratio = float(resp.json()[0]["buySellRatio"])
        except Exception as e:
            logger.debug(f"テイカー比率取得失敗: {e}")

        # ステーブルコイン供給（DeFiLlama）
        try:
            resp = requests.get(
                "https://stablecoins.llama.fi/stablecoins",
                params={"includePrices": "false"},
                timeout=15,
            )
            if resp.status_code == 200:
                total = sum(
                    float(coin.get("circulating", {}).get("peggedUSD", 0))
                    for coin in resp.json().get("peggedAssets", [])
                    if coin.get("symbol") in ("USDT", "USDC")
                )
                data.stablecoin_supply = total
                if self._prev_stablecoin > 0 and total > 0:
                    data.stablecoin_change_pct = (total / self._prev_stablecoin - 1) * 100
                self._prev_stablecoin = total
        except Exception as e:
            logger.debug(f"ステーブルコイン取得失敗: {e}")

        self._last_data = data
        logger.info(
            f"OnChain: OI=${data.oi_total/1e9:.2f}B (chg {data.oi_change_pct:+.1f}%), "
            f"FR={data.avg_funding*100:.4f}%, "
            f"L/S={data.long_short_ratio or 0:.2f}, "
            f"Taker={data.taker_buy_ratio or 0:.2f}"
        )
        return data

    def score(self) -> int:
        """-2 ~ +2 のスコアを算出。正=ロング圧力, 負=ショート圧力。"""
        data = self._last_data
        if data is None:
            data = self.collect()

        points = 0

        # 1. ファンディングレート（逆張り）
        fr = data.avg_funding
        if fr >= 0.0005:
            points -= 1   # ロング過多 → ショート有利
        elif fr <= -0.0005:
            points += 1   # ショート過多 → ロング有利

        # 2. ロング/ショート比率（逆張り）
        lsr = data.long_short_ratio
        if lsr is not None:
            if lsr >= 2.0:
                points -= 1   # ロング過多
            elif lsr <= 0.5:
                points += 1   # ショート過多

        # 3. テイカー買い/売り比率（順張り）
        tbr = data.taker_buy_ratio
        if tbr is not None:
            if tbr >= 1.2:
                points += 1   # 買い優勢
            elif tbr <= 0.8:
                points -= 1   # 売り優勢

        # 4. OI急増（方向一致時に増幅）
        if abs(data.oi_change_pct) >= 10:
            if points > 0:
                points = min(points + 1, 2)
            elif points < 0:
                points = max(points - 1, -2)

        result = max(-2, min(2, points))
        logger.info(f"OnChain スコア: {result:+d}")
        return result
