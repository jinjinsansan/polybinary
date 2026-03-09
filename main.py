"""Polymarket BTC Binary Options Auto-Trading Bot

BatchMF (5分) + Squeeze Observer (15分/30分) 同時稼働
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

BASE_DIR = Path(__file__).parent.resolve()
os.chdir(BASE_DIR)

PID_FILE = BASE_DIR / "logs" / "bot.pid"
STOP_FILE = BASE_DIR / "logs" / "bot.stop"

_has_console = sys.stdout is not None

(BASE_DIR / "logs").mkdir(exist_ok=True)

_log_handlers: list[logging.Handler] = [
    RotatingFileHandler(
        BASE_DIR / "logs" / "bot.log",
        maxBytes=5 * 1024 * 1024,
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

if not _has_console:
    sys.stdout = open(BASE_DIR / "logs" / "bot_stdout.log", "a", encoding="utf-8")
    sys.stderr = open(BASE_DIR / "logs" / "bot_stderr.log", "a", encoding="utf-8")

from core.streak3_runner import Streak3Runner
from core.squeeze_runner import SqueezeRunner
from engine.executor import OrderExecutor
from engine.money import MoneyManager
from notify.telegram import TelegramNotifier


def _is_process_running(pid: int) -> bool:
    try:
        import subprocess
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        return str(pid) in result.stdout
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _check_already_running() -> bool:
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text().strip())
        return _is_process_running(pid)
    except Exception:
        return False


def load_config() -> dict:
    load_dotenv(BASE_DIR / ".env.local")

    with open(BASE_DIR / "config.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    config["private_key"] = os.getenv("PRIVATE_KEY", "")
    config["funder"] = os.getenv("PM_FUNDER_ADDRESS", "")
    config["telegram_token"] = os.getenv("TELEGRAM_BOT_TOKEN", config.get("telegram_token", ""))
    config["telegram_chat_id"] = os.getenv("TELEGRAM_CHAT_ID", config.get("telegram_chat_id", ""))

    return config


def main():
    parser = argparse.ArgumentParser(description="Polymarket BTC Bot (Streak3)")
    parser.add_argument("--dry-run", action="store_true", help="ドライランモード")
    args = parser.parse_args()

    if _check_already_running():
        logger.error("別のBotインスタンスが既に起動中です。終了します。")
        sys.exit(1)

    PID_FILE.write_text(str(os.getpid()))
    STOP_FILE.unlink(missing_ok=True)

    config = load_config()
    dry_run = args.dry_run

    if dry_run:
        logger.info("=== ドライランモード ===")

    executor = OrderExecutor(
        private_key=config["private_key"],
        funder=config["funder"],
        dry_run=dry_run,
    )
    money = MoneyManager(max_position_usd=config["max_position_usd"])
    notifier = TelegramNotifier(config["telegram_token"], config["telegram_chat_id"])

    unit_size = config.get("unit_size_5m", 1.0)
    runner = Streak3Runner(
        config=config,
        money=money,
        executor=executor,
        notifier=notifier,
        unit_size=unit_size,
        offset=0,
        state_file="state_streak3.json",
    )

    thread = threading.Thread(target=runner.run, name="Streak3", daemon=True)

    # Squeeze Observer (15m/30m 観測モード)
    squeeze = SqueezeRunner(notifier=notifier, config=config)
    squeeze_thread = threading.Thread(target=squeeze.run, name="SqueezeObserver", daemon=True)

    notifier.notify_startup()
    logger.info("Bot開始: Streak3 (offset=0, 偶数スロット) + Squeeze Observer")
    logger.info(f"2連続逆張り, 1-2-3打法, 指値優先, unit=${unit_size}")

    thread.start()
    squeeze_thread.start()

    _shutdown_called = threading.Event()

    def shutdown_handler(signum=None, frame=None):
        if _shutdown_called.is_set():
            return
        _shutdown_called.set()
        logger.info("シャットダウン開始...")
        runner.stop()
        squeeze.stop()
        thread.join(timeout=30)
        squeeze_thread.join(timeout=10)
        try:
            stats = runner.get_stats()
            sq_stats = squeeze.get_stats()
            logger.info(f"Squeeze Observer stats: {sq_stats}")
            notifier.notify_shutdown(stats)
        except Exception as e:
            logger.error(f"停止通知エラー: {e}")
        PID_FILE.unlink(missing_ok=True)
        logger.info("シャットダウン完了")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown_handler)
    try:
        signal.signal(signal.SIGTERM, shutdown_handler)
    except (OSError, ValueError):
        pass

    try:
        while thread.is_alive():
            if STOP_FILE.exists():
                logger.info("停止ファイル検出。シャットダウン開始...")
                STOP_FILE.unlink(missing_ok=True)
                shutdown_handler()
                break
            thread.join(timeout=2)
    except KeyboardInterrupt:
        shutdown_handler()

    if not _shutdown_called.is_set():
        logger.error("スレッドが予期せず終了しました。")
        PID_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
