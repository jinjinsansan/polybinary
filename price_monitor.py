"""
価格乖離モニター
Binance / BingX / OKX / Bybit の中央値 vs Pyth（Polymarket解決オラクル）の乖離を記録
"""

import json
import logging
import statistics
import time
import os
from notify.telegram import TelegramNotifier
from datetime import datetime, timezone
from pathlib import Path

import requests

OUTPUT_FILE = Path("logs/price_divergence.jsonl")
INTERVAL = 5  # 秒（短縮して見落とし防止）
PYTH_BTC_ID = "0xe62df6c8b4a85fe1a67db44dc12de5db330f7ac66b72dc658afedf0f4a415b43"
ALERT_THRESHOLD = 30.0  # $30 以上で通知

notifier: TelegramNotifier | None = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("price_monitor")
OUTPUT_FILE.parent.mkdir(exist_ok=True)


def get_binance() -> float:
    r = requests.get(
        "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT", timeout=5
    )
    return float(r.json()["price"])


def get_bingx() -> float:
    r = requests.get(
        "https://open-api.bingx.com/openApi/spot/v1/ticker/price?symbol=BTC-USDT",
        timeout=5,
    )
    return float(r.json()["data"][0]["trades"][0]["price"])


def get_okx() -> float:
    r = requests.get(
        "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT", timeout=5
    )
    return float(r.json()["data"][0]["last"])


def get_bybit() -> float:
    r = requests.get(
        "https://api.bybit.com/v5/market/tickers?category=spot&symbol=BTCUSDT",
        timeout=5,
    )
    return float(r.json()["result"]["list"][0]["lastPrice"])


def get_pyth() -> float:
    r = requests.get(
        f"https://hermes.pyth.network/v2/updates/price/latest?ids[]={PYTH_BTC_ID}",
        timeout=5,
    )
    p = r.json()["parsed"][0]["price"]
    return float(p["price"]) * (10 ** int(p["expo"]))


def collect() -> dict | None:
    prices = {}
    fetchers = {
        "binance": get_binance,
        "bingx":   get_bingx,
        "okx":     get_okx,
        "bybit":   get_bybit,
    }
    for name, fn in fetchers.items():
        try:
            prices[name] = fn()
        except Exception as e:
            logger.warning(f"{name} 取得失敗: {e}")

    if len(prices) < 2:
        logger.error("取引所データ不足 → スキップ")
        return None

    try:
        pyth = get_pyth()
    except Exception as e:
        logger.warning(f"Pyth 取得失敗: {e}")
        return None

    fair = statistics.median(prices.values())
    divergence = pyth - fair

    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        **prices,
        "fair_median": round(fair, 2),
        "pyth": round(pyth, 2),
        "divergence": round(divergence, 2),
        "divergence_abs": round(abs(divergence), 2),
    }
    return record


def main():
    logger.info("=== 価格乖離モニター開始 ===")
    logger.info(f"記録先: {OUTPUT_FILE}  間隔: {INTERVAL}秒")

    global notifier
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if token and chat_id:
        notifier = TelegramNotifier(token, chat_id)
    else:
        notifier = None

    count = 0
    while True:
        rec = collect()
        if rec:
            with open(OUTPUT_FILE, "a") as f:
                f.write(json.dumps(rec) + "\n")

            count += 1
            sign = "+" if rec["divergence"] >= 0 else ""
            msg = (
                f"[{count:>4}] fair=${rec['fair_median']:,.1f}  "
                f"pyth=${rec['pyth']:,.1f}  "
                f"乖離={sign}{rec['divergence']:.1f}$"
            )
            logger.info(msg)

            if notifier and abs(rec["divergence"]) >= ALERT_THRESHOLD:
                notifier.send(
                    f"乖離アラート |{rec['divergence']:+.1f}$|\n"
                    f"fair=${rec['fair_median']:,.1f}  pyth=${rec['pyth']:,.1f}"
                )

        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
