"""Polymarket BTC Binary Options Auto-Trading Bot - クアッドシナリオ版

Scenario A (15m 順張り): エントリー :00, :30 | 1-2-3打法 $1/$2/$3
Scenario B (15m 逆張り): エントリー :15, :45 | 1-2-3打法 $1/$2/$3
Scenario C (5m  順張り): エントリー :00, :20, :40 | 1-2-3打法 $1/$2/$3
Scenario D (5m  逆張り): エントリー :10, :30, :50 | 1-2-3打法 $1/$2/$3
"""

import argparse
import logging
import os
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

import yaml
from dotenv import load_dotenv

# ========== 起動ディレクトリ固定（どこから実行しても動く） ==========
BASE_DIR = Path(__file__).parent.resolve()
os.chdir(BASE_DIR)

PID_FILE = BASE_DIR / "logs" / "bot.pid"
STOP_FILE = BASE_DIR / "logs" / "bot.stop"

# ========== headless検出（pythonw.exe では stdout が None） ==========
_has_console = sys.stdout is not None

# ========== ログ設定 ==========
(BASE_DIR / "logs").mkdir(exist_ok=True)

_log_handlers: list[logging.Handler] = [
    RotatingFileHandler(
        BASE_DIR / "logs" / "bot.log",
        maxBytes=5 * 1024 * 1024,  # 5MB でローテーション
        backupCount=3,
        encoding="utf-8",
    )
]
if _has_console:
    _log_handlers.append(logging.StreamHandler())

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=_log_handlers,
)
logger = logging.getLogger("polymarket-bot")

# headless時: ライブラリの print() が None に書いてクラッシュするのを防ぐ
if not _has_console:
    import io
    sys.stdout = open(BASE_DIR / "logs" / "bot_stdout.log", "a", encoding="utf-8")
    sys.stderr = open(BASE_DIR / "logs" / "bot_stderr.log", "a", encoding="utf-8")

from core.scenario_runner import ScenarioRunner
from core.state import BettingState
from engine.executor import OrderExecutor
from engine.judge import TradingJudge
from engine.money import MoneyManager
from notify.telegram import TelegramNotifier
from research.hyperliquid import HyperLiquidAnalyzer
from research.polymarket import PolymarketAnalyzer
from research.technical import TechnicalAnalyzer


def _is_process_running(pid: int) -> bool:
    """指定PIDのプロセスが実行中か確認（Windows対応）"""
    try:
        import subprocess
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        return str(pid) in result.stdout
    except Exception:
        # tasklist が使えない環境では os.kill で確認
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _check_already_running() -> bool:
    """PIDファイルで二重起動を検出"""
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text().strip())
        return _is_process_running(pid)
    except Exception:
        return False


def load_config() -> dict:
    """設定ファイルと環境変数を読み込む"""
    load_dotenv(BASE_DIR / ".env.local")

    with open(BASE_DIR / "config.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    config["private_key"] = os.getenv("PRIVATE_KEY", "")
    config["funder"] = os.getenv("PM_FUNDER_ADDRESS", "")
    config["telegram_token"] = os.getenv("TELEGRAM_BOT_TOKEN", config.get("telegram_token", ""))
    config["telegram_chat_id"] = os.getenv("TELEGRAM_CHAT_ID", config.get("telegram_chat_id", ""))

    return config


def main():
    parser = argparse.ArgumentParser(description="Polymarket BTC Binary Options Bot")
    parser.add_argument("--dry-run", action="store_true", help="ドライランモード")
    args = parser.parse_args()

    # 二重起動防止
    if _check_already_running():
        logger.error("別のBotインスタンスが既に起動中です（logs/bot.pid 参照）。終了します。")
        sys.exit(1)

    # PIDファイル書き込み
    PID_FILE.write_text(str(os.getpid()))
    STOP_FILE.unlink(missing_ok=True)  # 残留停止ファイルを削除

    config = load_config()
    dry_run = args.dry_run

    if dry_run:
        logger.info("=== ドライランモード ===")

    # === 共有コンポーネント初期化 ===
    executor = OrderExecutor(
        private_key=config["private_key"],
        funder=config["funder"],
        dry_run=dry_run,
    )
    money = MoneyManager(max_position_usd=config["max_position_usd"])

    analyzers = {
        "hl": HyperLiquidAnalyzer(),
        "pm": PolymarketAnalyzer(executor.client),
        "tech": TechnicalAnalyzer(
            candle_count=config.get("technical_candle_count", 100),
        ),
    }
    judge = TradingJudge(analyzers)
    notifier = TelegramNotifier(config["telegram_token"], config["telegram_chat_id"])

    # === シナリオ別ステート ===
    state_a = BettingState(unit_size=config["unit_size"], state_file=str(BASE_DIR / "state_a.json"))
    state_b = BettingState(unit_size=config["unit_size"], state_file=str(BASE_DIR / "state_b.json"))
    state_c = BettingState(unit_size=config.get("unit_size_5m", 1.0), state_file=str(BASE_DIR / "state_c.json"))
    state_d = BettingState(unit_size=config.get("unit_size_5m", 1.0), state_file=str(BASE_DIR / "state_d.json"))

    # === シナリオランナー作成 ===
    runner_a = ScenarioRunner(
        label="Scenario A",
        slot_minutes=[0, 30],
        trade_type="順張り",
        use_martingale=True,
        state=state_a,
        config=config,
        judge=judge,
        money=money,
        executor=executor,
        notifier=notifier,
    )
    runner_b = ScenarioRunner(
        label="Scenario B",
        slot_minutes=[15, 45],
        trade_type="逆張り",
        use_martingale=True,
        state=state_b,
        config=config,
        judge=judge,
        money=money,
        executor=executor,
        notifier=notifier,
        market_timeframe="15m",
        result_timeout_minutes=30,
    )
    runner_c = ScenarioRunner(
        label="Scenario C",
        slot_minutes=[0, 20, 40],
        trade_type="順張り",
        use_martingale=True,
        state=state_c,
        config=config,
        judge=judge,
        money=money,
        executor=executor,
        notifier=notifier,
        market_timeframe="5m",
        result_timeout_minutes=20,
    )
    runner_d = ScenarioRunner(
        label="Scenario D",
        slot_minutes=[10, 30, 50],
        trade_type="逆張り",
        use_martingale=True,
        state=state_d,
        config=config,
        judge=judge,
        money=money,
        executor=executor,
        notifier=notifier,
        market_timeframe="5m",
        result_timeout_minutes=20,
    )

    # === スレッド起動 ===
    thread_a = threading.Thread(target=runner_a.run, name="ScenarioA", daemon=True)
    thread_b = threading.Thread(target=runner_b.run, name="ScenarioB", daemon=True)
    thread_c = threading.Thread(target=runner_c.run, name="ScenarioC", daemon=True)
    thread_d = threading.Thread(target=runner_d.run, name="ScenarioD", daemon=True)

    notifier.notify_startup()
    logger.info("Bot開始: クアッドシナリオ (A/B=15m :00/:30 :15/:45, C/D=5m :00/:20/:40 :10/:30/:50)")

    thread_a.start()
    thread_b.start()
    thread_c.start()
    thread_d.start()

    # === グレースフルシャットダウン ===
    _shutdown_called = threading.Event()

    def shutdown_handler(signum=None, frame=None):
        if _shutdown_called.is_set():
            return
        _shutdown_called.set()
        logger.info("シャットダウン開始...")
        for r in [runner_a, runner_b, runner_c, runner_d]:
            r.stop()
        for t in [thread_a, thread_b, thread_c, thread_d]:
            t.join(timeout=20)
        try:
            notifier.notify_shutdown_all({
                "Scenario A [15m]": state_a.get_stats(),
                "Scenario B [15m]": state_b.get_stats(),
                "Scenario C [5m]":  state_c.get_stats(),
                "Scenario D [5m]":  state_d.get_stats(),
            })
        except Exception as e:
            logger.error(f"停止通知エラー: {e}")
        PID_FILE.unlink(missing_ok=True)
        logger.info("シャットダウン完了")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown_handler)
    try:
        signal.signal(signal.SIGTERM, shutdown_handler)
    except (OSError, ValueError):
        pass  # Windows では SIGTERM 非対応のため無視

    # === メインループ: STOPファイル監視 + スレッド死活監視 ===
    try:
        while any(t.is_alive() for t in [thread_a, thread_b, thread_c, thread_d]):
            if STOP_FILE.exists():
                logger.info("停止ファイル検出 (logs/bot.stop)。グレースフルシャットダウン開始...")
                STOP_FILE.unlink(missing_ok=True)
                shutdown_handler()
                break
            for t in [thread_a, thread_b, thread_c, thread_d]:
                t.join(timeout=2)
    except KeyboardInterrupt:
        shutdown_handler()

    # スレッドが異常終了した場合のフォールバック
    if not _shutdown_called.is_set():
        logger.error("全スレッドが予期せず終了しました。")
        PID_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
