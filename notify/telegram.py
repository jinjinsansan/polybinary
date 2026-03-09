"""Telegram通知システム"""

import logging

import requests

logger = logging.getLogger("polymarket-bot.notify.telegram")


class TelegramNotifier:
    """Telegram Bot APIを通じて通知を送信"""

    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self.enabled = bool(bot_token and chat_id)

        if not self.enabled:
            logger.warning("Telegram通知無効: bot_tokenまたはchat_idが未設定")

    def send(self, message: str, parse_mode: str | None = None):
        """メッセージを送信。parse_mode=None でプレーンテキスト送信"""
        if not self.enabled:
            logger.info(f"[通知] {message}")
            return

        try:
            payload: dict = {"chat_id": self.chat_id, "text": message}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            resp = requests.post(
                f"{self.base_url}/sendMessage",
                json=payload,
                timeout=10,
            )
            if not resp.ok:
                logger.error(f"Telegram送信エラー: {resp.status_code} {resp.text}")
        except Exception as e:
            logger.error(f"Telegram送信エラー: {e}")

    def notify_entry(self, data: dict):
        """エントリー通知"""
        scores = data["scores"]
        msg = (
            f"*エントリー*\n"
            f"方向: {data['direction']}\n"
            f"タイプ: {data['trade_type']}\n"
            f"ベットサイズ: ${data['bet_size']}\n"
            f"1-2-3ステップ: {data['step']}\n\n"
            f"*3本柱スコア*\n"
            f"HL オンチェーン: {scores['hyperliquid_onchain']:+d}\n"
            f"PM 参加者: {scores['polymarket_flow']:+d}\n"
            f"テクニカル: {scores['technical_sr']:+d}\n"
            f"合計: {data['total_score']:+d}"
        )
        self.send(msg, parse_mode="Markdown")

    def notify_entry_scenario(self, data: dict, label: str):
        """シナリオ付きエントリー通知"""
        scores = data["scores"]
        tf = data.get("market_timeframe", "15m")
        macro = scores.get("macro_trend", 0)
        macd  = scores.get("macd_divergence", 0)
        mom   = scores.get("momentum", 0)
        ob    = scores.get("orderbook", 0)
        st    = scores.get("structure", 0)
        tf    = scores.get("time_filter", 0)
        balance = data.get("balance", 0.0)
        msg = (
            f"*{label} [{tf}] エントリー*\n"
            f"方向: {data['direction']}\n"
            f"タイプ: {data['trade_type']}\n"
            f"ベットサイズ: ${data['bet_size']}\n"
            f"ステップ: {data['step']}\n\n"
            f"*シグナル*\n"
            f"マクロ(4h+1h):  {macro:+d}\n"
            f"MACDダイバージェンス: {macd:+d}\n"
            f"短期モメンタム: {mom:+d}\n"
            f"板インバランス: {ob:+d}\n"
            f"構造: {st:+d}  時間帯: {tf:+d}\n"
            f"合計: {data['total_score']:+d}\n\n"
            f"*残高*\n"
            f"キャッシュ: ${balance:.2f}"
        )
        self.send(msg, parse_mode="Markdown")

    def notify_result(self, data: dict):
        """結果通知"""
        status = "勝ち" if data["won"] else "負け"
        msg = (
            f"*結果: {status}*\n"
            f"損益: ${data['pnl']:+.2f}\n"
            f"セッション損益: ${data['session_pnl']:+.2f}\n"
            f"戦績: {data['wins']}勝 {data['losses']}敗\n"
            f"次のベット: ${data['next_bet_size']}"
        )
        self.send(msg, parse_mode="Markdown")

    def notify_result_scenario(self, data: dict, label: str):
        """シナリオ付き結果通知"""
        status = "勝ち" if data["won"] else "負け"
        tf = data.get("market_timeframe", "15m")
        balance = data.get("balance", 0.0)
        msg = (
            f"*{label} [{tf}] 結果: {status}*\n"
            f"損益: ${data['pnl']:+.2f}\n"
            f"セッション損益: ${data['session_pnl']:+.2f}\n"
            f"戦績: {data['wins']}勝 {data['losses']}敗\n"
            f"次のベット: ${data['next_bet_size']}\n\n"
            f"*残高*\n"
            f"キャッシュ: ${balance:.2f}"
        )
        self.send(msg, parse_mode="Markdown")

    def notify_skip(self, result: dict, label: str = "", balance: float = 0.0):
        """スキップ通知（プレーンテキスト）"""
        score = result.get("total", 0)
        scores = result.get("scores", {})
        prefix = f"[{label}] " if label else ""
        macro = scores.get("macro_trend", 0)
        macd  = scores.get("macd_divergence", 0)
        mom   = scores.get("momentum", 0)
        ob    = scores.get("orderbook", 0)
        st    = scores.get("structure", 0)
        tf    = scores.get("time_filter", 0)
        self.send(
            f"{prefix}見送り score={score:+d}\n"
            f"Macro={macro:+d} MACD={macd:+d} Mom={mom:+d} OB={ob:+d} ST={st:+d} TF={tf:+d}\n"
            f"キャッシュ: ${balance:.2f}"
        )

    def notify_entry_mf(self, data: dict, label: str):
        """MF/MRエントリー通知"""
        strategy = data.get("strategy", "MR")
        balance = data.get("balance", 0.0)
        msg = (
            f"[{label} {strategy}] エントリー\n"
            f"方向: {data['direction']}\n"
            f"前回結果: {data['prev_result']} → {'同方向' if strategy == 'MF' else '逆方向'}\n"
            f"ベットサイズ: ${data['bet_size']}\n"
            f"ステップ: {data['step']}\n"
            f"市場: {data['market']}\n"
            f"残高: ${balance:.2f}"
        )
        self.send(msg)

    def notify_error(self, error: str):
        """エラー通知（プレーンテキスト - 特殊文字を含む場合に安全）"""
        self.send(f"エラー: {error[:200]}")

    def notify_startup(self):
        """起動通知"""
        self.send("Bot起動しました！")

    def notify_shutdown(self, stats: dict):
        """停止通知"""
        msg = (
            f"*Bot停止*\n"
            f"総取引: {stats['total_trades']}回\n"
            f"戦績: {stats['wins']}勝 {stats['losses']}敗\n"
            f"勝率: {stats['win_rate']:.1f}%\n"
            f"セッション損益: ${stats['session_pnl']:+.2f}"
        )
        self.send(msg, parse_mode="Markdown")

    def notify_shutdown_dual(self, stats_a: dict, stats_b: dict):
        """デュアルシナリオ停止通知"""
        self.notify_shutdown_all({"Scenario A": stats_a, "Scenario B": stats_b})

    def notify_shutdown_all(self, stats_map: dict):
        """全シナリオ停止通知"""
        def _fmt(label: str, s: dict) -> str:
            return (
                f"*{label}*\n"
                f"  取引: {s['total_trades']}回 | "
                f"{s['wins']}勝 {s['losses']}敗 ({s['win_rate']:.1f}%)\n"
                f"  損益: ${s['session_pnl']:+.2f}"
            )

        total_trades = sum(s["total_trades"] for s in stats_map.values())
        total_pnl = sum(s["session_pnl"] for s in stats_map.values())

        lines = "\n\n".join(_fmt(label, s) for label, s in stats_map.items())
        msg = (
            f"*Bot停止*\n\n"
            f"{lines}\n\n"
            f"合計: {total_trades}取引, ${total_pnl:+.2f}"
        )
        self.send(msg, parse_mode="Markdown")
