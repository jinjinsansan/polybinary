"""スロットタイミング・ユーティリティ

15分バイナリーオプション向け。各シナリオが自分のスロット時刻に合わせて
sleep → リサーチ → BET → 結果待ちを繰り返す。
"""

import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger("polymarket-bot.scheduler")


def next_slot_timestamp(slot_minutes: list[int], lead_seconds: int = 300) -> float:
    """次のスロット時刻（リサーチ開始時刻）のUNIXタイムスタンプを返す。

    Args:
        slot_minutes: エントリーの分リスト (例: [0, 30] or [15, 45])
        lead_seconds: エントリーの何秒前にリサーチを開始するか (default: 300 = 5分前)

    Returns:
        次のリサーチ開始時刻のUNIXタイムスタンプ
    """
    now = datetime.now(timezone.utc)
    current_ts = now.timestamp()

    from datetime import timedelta

    candidates = []
    for slot_min in slot_minutes:
        # 現在時刻の同じ時間内のスロットを計算
        candidate = now.replace(minute=slot_min, second=0, microsecond=0)
        research_ts = candidate.timestamp() - lead_seconds

        # リサーチ開始が未来になるまで1時間ずつ進める
        while research_ts <= current_ts:
            candidate = candidate + timedelta(hours=1)
            research_ts = candidate.timestamp() - lead_seconds

        candidates.append(research_ts)

    # 最も近い候補を返す
    next_ts = min(candidates)
    next_dt = datetime.fromtimestamp(next_ts, tz=timezone.utc)
    entry_dt = datetime.fromtimestamp(next_ts + lead_seconds, tz=timezone.utc)
    logger.info(
        f"次スロット: リサーチ {next_dt.strftime('%H:%M:%S')} UTC → "
        f"エントリー {entry_dt.strftime('%H:%M:%S')} UTC"
    )
    return next_ts


def sleep_until(target_ts: float) -> None:
    """指定のUNIXタイムスタンプまでスリープする。

    Args:
        target_ts: 目標のUNIXタイムスタンプ
    """
    now = time.time()
    wait = target_ts - now
    if wait > 0:
        dt = datetime.fromtimestamp(target_ts, tz=timezone.utc)
        logger.info(f"{wait:.0f}秒スリープ (目標: {dt.strftime('%H:%M:%S')} UTC)")
        time.sleep(wait)
