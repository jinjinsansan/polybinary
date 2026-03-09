"""注文実行エンジン - Polymarket CLOB API + Gamma API"""

import json
import logging
import time

import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import BalanceAllowanceParams, ApiCreds, OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY

logger = logging.getLogger("polymarket-bot.engine.executor")

GAMMA_API = "https://gamma-api.polymarket.com"


class OrderExecutor:
    """Polymarket CLOB APIを通じて注文を実行"""

    def __init__(
        self,
        private_key: str,
        funder: str,
        dry_run: bool = False,
    ):
        self.dry_run = dry_run
        self.client = ClobClient(
            host="https://clob.polymarket.com",
            key=private_key,
            chain_id=137,
            signature_type=2,
            funder=funder,
        )
        self._cached_balance: float = 999.0  # ネットワークエラー時のフォールバック用
        # ウォレットからAPI認証情報を自動導出
        self._refresh_api_creds()
        logger.info("Polymarket API認証完了")

    def _refresh_api_creds(self):
        """API認証情報を再取得（401エラー時のリカバリ用）"""
        try:
            derived_creds = self.client.create_or_derive_api_creds()
            self.client.set_api_creds(derived_creds)
            logger.info("API認証情報を再取得しました")
        except Exception as e:
            logger.error(f"API認証再取得エラー: {e}")

    def get_best_ask(self, token_id: str) -> float | None:
        """板の最良売り価格(best ask)を取得"""
        try:
            book = self.client.get_order_book(token_id)
            asks = book.asks if hasattr(book, "asks") else book.get("asks", [])
            if not asks:
                return None
            # 最も安いaskを返す
            best = min(float(a.price if hasattr(a, "price") else a["price"]) for a in asks)
            return round(best, 2)
        except Exception as e:
            logger.warning(f"板取得エラー: {e}")
            return None

    @staticmethod
    def _calc_size(amount_usd: float, price: float) -> float:
        """API精度制約を満たすトークン数量を計算。

        Polymarket制約:
          - makingAmount (USDC = size * price): 小数2桁以内 かつ 最低 $1.00
          - takingAmount (tokens = size)       : 小数4桁以内
        """
        import math
        MIN_MAKER = 1.00  # Polymarket 最小注文額
        raw = amount_usd / price

        # 1. budget内で精度OK かつ MIN_MAKER以上のsizeを探す（大きい桁から）
        for decimals in range(4, -1, -1):
            size = math.floor(raw * (10 ** decimals)) / (10 ** decimals)
            if size <= 0:
                continue
            maker = size * price
            if abs(round(maker, 2) - maker) < 1e-9 and maker >= MIN_MAKER:
                return size

        # 2. budget内では MIN_MAKER を満たせない → 最小限だけ超えるsizeを探す
        min_raw = MIN_MAKER / price
        for decimals in range(0, 5):  # 整数から試す（最も精度問題が出にくい）
            size = math.ceil(min_raw * (10 ** decimals)) / (10 ** decimals)
            maker = size * price
            if abs(round(maker, 2) - maker) < 1e-9 and maker >= MIN_MAKER:
                return size

        return math.ceil(min_raw)  # 最終フォールバック（整数切り上げ）

    def place_bet(self, token_id: str, amount_usd: float, price: float) -> dict:
        """バイナリーオプションにBETする

        Args:
            token_id: トークンID
            amount_usd: 投入するUSD額 (例: $1)
            price: 購入価格 (例: 0.50)
        """
        size = self._calc_size(amount_usd, price)

        if self.dry_run:
            logger.info(f"[DRY RUN] BET: token={token_id[:20]}..., ${amount_usd} ({size:.1f}枚 @ {price})")
            return {"status": "dry_run", "token_id": token_id, "amount_usd": amount_usd, "size": size, "price": price}

        # FOK失敗時は価格を +0.01 ずつ上げて最大3回リトライ（上限 0.97）
        prices_to_try = []
        for step in range(3):
            p = round(price + step * 0.01, 2)
            if p > 0.97:
                break
            prices_to_try.append(p)

        auth_retried = False
        for try_price in prices_to_try:
            order_args = OrderArgs(
                price=try_price,
                size=self._calc_size(amount_usd, try_price),
                side=BUY,
                token_id=token_id,
            )
            try:
                signed_order = self.client.create_order(order_args)
                result = self.client.post_order(signed_order, OrderType.FOK)
                if try_price != price:
                    logger.info(f"価格 {try_price} でリトライ成功")
                logger.info(f"注文結果: {result}")
                return result
            except Exception as e:
                err_str = str(e)
                if ("401" in err_str or "Unauthorized" in err_str or "invalid signature" in err_str) and not auth_retried:
                    logger.warning("注文で認証エラー。API認証を再取得して再試行...")
                    self._refresh_api_creds()
                    auth_retried = True
                    # 同じ価格で即リトライ（prices_to_try ループを継続）
                    try:
                        signed_order = self.client.create_order(order_args)
                        result = self.client.post_order(signed_order, OrderType.FOK)
                        logger.info(f"注文結果: {result}")
                        return result
                    except Exception:
                        pass
                elif "fully filled" in err_str or "FOK" in err_str:
                    logger.warning(f"FOK失敗 @ {try_price}。次の価格で再試行...")
                    continue
                else:
                    raise

        raise Exception(f"FOK注文失敗: {prices_to_try} 全価格で約定不能")

    def place_limit_bet(self, token_id: str, amount_usd: float, price: float = 0.50) -> dict:
        """指値注文（GTC）を発注する

        Args:
            token_id: トークンID
            amount_usd: 投入するUSD額
            price: 指値価格（デフォルト0.50）
        Returns:
            注文結果 dict（orderIDを含む）
        """
        size = self._calc_size(amount_usd, price)

        if self.dry_run:
            logger.info(f"[DRY RUN] LIMIT BET: token={token_id[:20]}..., ${amount_usd} ({size:.1f}枚 @ {price})")
            return {"status": "dry_run", "orderID": "dry_run_limit", "size": size, "price": price}

        order_args = OrderArgs(
            price=price,
            size=size,
            side=BUY,
            token_id=token_id,
        )

        auth_retried = False
        for attempt in range(2):
            try:
                signed_order = self.client.create_order(order_args)
                result = self.client.post_order(signed_order, OrderType.GTC)
                logger.info(f"指値注文発注: {result}")
                return result
            except Exception as e:
                err_str = str(e)
                if ("401" in err_str or "Unauthorized" in err_str) and not auth_retried:
                    logger.warning("指値注文で認証エラー。API認証を再取得して再試行...")
                    self._refresh_api_creds()
                    auth_retried = True
                    continue
                raise

        raise Exception("指値注文失敗: 認証リトライ後も失敗")

    def check_order_filled(self, order_id: str) -> str | None:
        """注文の約定状態を確認

        Returns:
            "matched" (約定済み), "live" (未約定), None (エラー)
        """
        if self.dry_run:
            return "matched"
        try:
            order = self.client.get_order(order_id)
            if isinstance(order, dict):
                return order.get("status", None)
            return None
        except Exception as e:
            logger.warning(f"注文状態確認エラー: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """未約定の注文をキャンセル"""
        if self.dry_run:
            return True
        try:
            self.client.cancel(order_id)
            logger.info(f"注文キャンセル: {order_id}")
            return True
        except Exception as e:
            logger.warning(f"注文キャンセルエラー: {e}")
            return False

    def get_balance(self) -> float:
        """Polymarket上のUSDC残高を取得"""
        if self.dry_run:
            return 1000.0

        for attempt in range(2):
            try:
                params = BalanceAllowanceParams(
                    asset_type="COLLATERAL",
                    signature_type=2,
                )
                result = self.client.get_balance_allowance(params)
                balance_raw = result.get("balance", "0")
                balance = int(balance_raw) / 1_000_000
                logger.info(f"残高: ${balance:.2f}")
                self._cached_balance = balance  # 正常取得時にキャッシュ更新
                return balance
            except Exception as e:
                err_str = str(e)
                if "401" in err_str or "Unauthorized" in err_str or "api key" in err_str.lower():
                    if attempt == 0:
                        logger.warning("残高取得で401。API認証を再取得して再試行...")
                        self._refresh_api_creds()
                        continue
                # ネットワークエラーはキャッシュ残高で継続（0を返してトレードを止めない）
                logger.warning(f"残高取得エラー（ネットワーク）: {e} → キャッシュ残高 ${self._cached_balance:.2f} を使用")
                return self._cached_balance
        return self._cached_balance

    def find_active_btc_binary(self, timeframe: str = "5m") -> dict | None:
        """次に開始するBTC Up/Down市場を検索

        Gamma API経由で btc-updown-{timeframe}-{timestamp} slugを探す。
        """
        try:
            if self.dry_run:
                logger.info("[DRY RUN] ダミー市場を返します")
                return {
                    "condition_id": "dry_run_condition",
                    "up_token": "dry_run_up",
                    "down_token": "dry_run_down",
                    "question": "Bitcoin Up or Down (DRY RUN)",
                    "slug": "dry_run",
                }

            now_ts = int(time.time())

            if timeframe == "5m":
                interval = 300
            else:  # 15m
                interval = 900

            # 次の区切り時刻から数個先まで探す
            next_slot = (now_ts // interval + 1) * interval

            for offset in range(0, 12):
                ts = next_slot + (offset * interval)
                slug = f"btc-updown-{timeframe}-{ts}"

                resp = requests.get(
                    f"{GAMMA_API}/events",
                    params={"slug": slug},
                    timeout=10,
                )

                if resp.status_code != 200:
                    continue

                data = resp.json()
                if not data:
                    continue

                event = data[0]
                if not event.get("active") or event.get("closed"):
                    continue

                market = event["markets"][0]
                clob_tokens = market.get("clobTokenIds", "[]")
                if isinstance(clob_tokens, str):
                    clob_tokens = json.loads(clob_tokens)

                outcomes = market.get("outcomes", "[]")
                if isinstance(outcomes, str):
                    outcomes = json.loads(outcomes)

                # outcomes = ["Up", "Down"], tokens[0] = Up, tokens[1] = Down
                up_token = clob_tokens[0] if len(clob_tokens) > 0 else None
                down_token = clob_tokens[1] if len(clob_tokens) > 1 else None

                result = {
                    "condition_id": market.get("conditionId", ""),
                    "up_token": up_token,
                    "down_token": down_token,
                    "question": market.get("question", ""),
                    "slug": slug,
                    "end_date": market.get("endDate", ""),
                    "outcomes": outcomes,
                }

                logger.info(f"市場発見: {result['question']} (slug={slug})")
                return result

            logger.info(f"アクティブなBTC {timeframe}市場なし")
            return None

        except Exception as e:
            logger.error(f"市場検索エラー: {e}")
            return None

    def check_result(self, condition_id: str) -> str | None:
        """バイナリーオプションの結果を確認 (Up or Down)"""
        if self.dry_run:
            return None

        try:
            market = self.client.get_market(condition_id)
            # Polymarket resolved markets
            if isinstance(market, dict):
                if market.get("closed") or market.get("resolved"):
                    # Check which token won
                    tokens = market.get("tokens", [])
                    for t in tokens:
                        if float(t.get("price", 0)) > 0.9:
                            return t.get("outcome", None)
                return None
            return None
        except Exception as e:
            logger.warning(f"結果確認エラー: {e}")
            return None

    def check_result_gamma(self, slug: str) -> str | None:
        """Gamma API経由で結果を確認"""
        if self.dry_run:
            return None

        try:
            resp = requests.get(
                f"{GAMMA_API}/events",
                params={"slug": slug},
                timeout=10,
            )
            if resp.status_code != 200:
                return None

            data = resp.json()
            if not data:
                return None

            event = data[0]
            if not event.get("closed"):
                return None

            market = event["markets"][0]
            outcomes = market.get("outcomes", "[]")
            if isinstance(outcomes, str):
                outcomes = json.loads(outcomes)

            outcome_prices = market.get("outcomePrices", "[]")
            if isinstance(outcome_prices, str):
                outcome_prices = json.loads(outcome_prices)

            # 勝ったアウトカム(price=1)を返す
            for i, price in enumerate(outcome_prices):
                if float(price) > 0.9 and i < len(outcomes):
                    return outcomes[i]  # "Up" or "Down"

            return None

        except Exception as e:
            logger.warning(f"Gamma結果確認エラー: {e}")
            return None

    def wait_for_result(self, market: dict, timeout_seconds: int = 1200) -> str | None:
        """市場の解決を待つ (Up or Down)"""
        if self.dry_run:
            import random
            result = random.choice(["Up", "Down"])
            logger.info(f"[DRY RUN] ランダム結果: {result}")
            return result

        slug = market.get("slug", "")
        condition_id = market.get("condition_id", "")

        logger.info(f"結果待ち (最大{timeout_seconds}秒)...")
        start = time.time()
        while time.time() - start < timeout_seconds:
            # Gamma APIで確認
            resolved = self.check_result_gamma(slug)
            if resolved is not None:
                logger.info(f"結果確定: {resolved}")
                return resolved

            time.sleep(15)

        logger.warning("タイムアウト。結果不明。")
        return None
