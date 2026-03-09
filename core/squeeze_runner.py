"""Squeeze Engine Observer - Fair Probability x Polymarket Edge検知

bingx Squeeze Botが算出するFair Probabilityを使い、
15分・30分BTCバイナリーオプションのEdgeを観測・記録する。

観測モード: BETせず、シグナルのログ記録とTelegram通知のみ。
結果照合: シグナル/ニアミス発生後、市場解決時に的中判定を自動記録。
"""

import json
import logging
import re
import time
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

logger = logging.getLogger("polymarket-bot.squeeze")

GAMMA_API = "https://gamma-api.polymarket.com"
FAIR_PROB_PATH = Path(r"E:\dev\Cusor\bingx\logs\squeeze\fair_prob_latest.json")
SIGNAL_LOG = Path("logs/squeeze_signals.jsonl")
VERIFY_LOG = Path("logs/squeeze_verify.jsonl")

# Distance thresholds per timeframe
DISTANCE_THRESHOLDS = {
    "15m": 0.40,
    "30m": 0.60,
}

MIN_EDGE = 0.10
MIN_SQUEEZE_SCORE = 60
POLL_INTERVAL = 60  # seconds
DATA_MAX_AGE = 120  # seconds
REPORT_INTERVAL = 600  # 10分ごとにTelegram定期レポート


def _bar(value: float, max_val: float, width: int = 10) -> str:
    ratio = max(0.0, min(1.0, value / max_val)) if max_val > 0 else 0
    filled = round(ratio * width)
    return "#" * filled + "-" * (width - filled)


def _check_mark(ok: bool) -> str:
    return "OK" if ok else "--"


class SqueezeRunner:
    """Squeeze signal observer for 15m/30m markets."""

    def __init__(self, notifier, config=None):
        self.notifier = notifier
        self.config = config or {}
        self._stop = threading.Event()
        self.stats = {
            "cycles": 0,
            "signals_buy_yes": 0,
            "signals_buy_no": 0,
            "signals_no_trade": 0,
        }
        self._notified_slugs: set[str] = set()
        self._last_report_time = 0.0

        # 結果照合: 解決待ちリスト
        # [{slug, action, direction, edge, timeframe, signal_time, conditions_met, ...}]
        self._pending: list[dict] = []
        self._verify_stats = {
            "full_signal": {"correct": 0, "wrong": 0},   # 全条件クリア
            "edge_only": {"correct": 0, "wrong": 0},      # Edge>=0.10のみ
        }

    def stop(self):
        self._stop.set()

    def run(self):
        logger.info("Squeeze Observer開始 (観測モード + 結果照合)")

        while not self._stop.is_set():
            try:
                self._check_pending_results()
                self._poll_cycle()
            except Exception as e:
                logger.error(f"Squeeze Observer エラー: {e}", exc_info=True)

            self._stop.wait(timeout=POLL_INTERVAL)

        logger.info("Squeeze Observer停止")

    # ------------------------------------------------------------------
    def _poll_cycle(self):
        signal = self._read_fair_prob()
        if signal is None:
            return

        self.stats["cycles"] += 1

        best_eval = None

        for timeframe in ["15m", "30m"]:
            markets = self._find_markets(timeframe)
            for market in markets:
                ev = self._evaluate_market(market, signal, timeframe)
                if ev and (best_eval is None or ev["best_edge"] > best_eval["best_edge"]):
                    best_eval = ev

        # 10分ごとの定期レポート
        now = time.time()
        if now - self._last_report_time >= REPORT_INTERVAL:
            self._send_periodic_report(signal, best_eval)
            self._last_report_time = now

    # ------------------------------------------------------------------
    def _read_fair_prob(self) -> dict | None:
        if not FAIR_PROB_PATH.exists():
            return None
        try:
            data = json.loads(FAIR_PROB_PATH.read_text(encoding="utf-8"))
            age = time.time() - data.get("ts", 0)
            if age > DATA_MAX_AGE:
                return None
            return data
        except Exception as e:
            logger.warning(f"fair_prob読み取りエラー: {e}")
            return None

    # ------------------------------------------------------------------
    def _find_markets(self, timeframe: str) -> list[dict]:
        now_ts = int(time.time())

        if timeframe == "15m":
            interval = 900
        elif timeframe == "30m":
            interval = 1800
        else:
            return []

        next_slot = (now_ts // interval + 1) * interval
        results = []

        for offset in range(0, 4):
            ts = next_slot + offset * interval
            slug = f"btc-updown-{timeframe}-{ts}"

            try:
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

                outcome_prices = market.get("outcomePrices", "[]")
                if isinstance(outcome_prices, str):
                    outcome_prices = json.loads(outcome_prices)

                outcomes = market.get("outcomes", "[]")
                if isinstance(outcomes, str):
                    outcomes = json.loads(outcomes)

                clob_tokens = market.get("clobTokenIds", "[]")
                if isinstance(clob_tokens, str):
                    clob_tokens = json.loads(clob_tokens)

                yes_price = float(outcome_prices[0]) if outcome_prices else 0.50
                no_price = float(outcome_prices[1]) if len(outcome_prices) > 1 else 0.50

                question = market.get("question", "")
                strike = self._extract_strike(question)

                results.append({
                    "slug": slug,
                    "question": question,
                    "yes_price": yes_price,
                    "no_price": no_price,
                    "strike_price": strike,
                    "is_updown": "up or down" in question.lower(),
                    "up_token": clob_tokens[0] if clob_tokens else None,
                    "down_token": clob_tokens[1] if len(clob_tokens) > 1 else None,
                    "condition_id": market.get("conditionId", ""),
                    "end_date": market.get("endDate", ""),
                })

            except Exception as e:
                logger.debug(f"市場検索エラー ({slug}): {e}")
                continue

        return results

    # ------------------------------------------------------------------
    @staticmethod
    def _extract_strike(question: str) -> float:
        match = re.search(r'\$([0-9,]+(?:\.[0-9]+)?)', question)
        if match:
            return float(match.group(1).replace(",", ""))
        return 0.0

    # ------------------------------------------------------------------
    def _evaluate_market(self, market: dict, signal: dict, timeframe: str) -> dict | None:
        slug = market["slug"]

        btc_price = signal["btc_price"]
        fair_up = signal["fair_prob_up"]
        fair_down = signal["fair_prob_down"]
        yes_price = market["yes_price"]
        no_price = market["no_price"]
        strike = market["strike_price"]

        edge_yes = fair_up - yes_price
        edge_no = fair_down - no_price

        if market.get("is_updown", False):
            distance_pct = 0.0
        elif btc_price > 0 and strike > 0:
            distance_pct = abs(btc_price - strike) / btc_price * 100
        else:
            distance_pct = 999.0

        threshold = DISTANCE_THRESHOLDS.get(timeframe, 1.0)

        triggers = signal.get("triggers", {})
        upside_trigger = triggers.get("upside", False)
        downside_trigger = triggers.get("downside", False)

        ss_score = signal.get("ss_score", 0)
        ls_score = signal.get("ls_score", 0)

        # ----- 判定 -----
        action = "NO_TRADE"
        edge = 0.0
        reasons: list[str] = []

        if (edge_yes >= MIN_EDGE
                and ss_score >= MIN_SQUEEZE_SCORE
                and upside_trigger
                and distance_pct < threshold):
            action = "BUY_YES"
            edge = edge_yes
            reasons = [
                f"edge_yes={edge_yes:+.3f}",
                f"ss={ss_score:.0f}",
                "upside_trigger",
                f"dist={distance_pct:.3f}%",
            ]
        elif (edge_no >= MIN_EDGE
                and ls_score >= MIN_SQUEEZE_SCORE
                and downside_trigger
                and distance_pct < threshold):
            action = "BUY_NO"
            edge = edge_no
            reasons = [
                f"edge_no={edge_no:+.3f}",
                f"ls={ls_score:.0f}",
                "downside_trigger",
                f"dist={distance_pct:.3f}%",
            ]
        else:
            if edge_yes < MIN_EDGE and edge_no < MIN_EDGE:
                reasons.append(f"edge不足(Y:{edge_yes:+.3f} N:{edge_no:+.3f})")
            if ss_score < MIN_SQUEEZE_SCORE and ls_score < MIN_SQUEEZE_SCORE:
                reasons.append(f"score不足(SS:{ss_score:.0f} LS:{ls_score:.0f})")
            if not upside_trigger and not downside_trigger:
                reasons.append("trigger未発火")
            if distance_pct >= threshold:
                reasons.append(f"dist超過({distance_pct:.3f}%>={threshold}%)")

        # ----- ログ記録 -----
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "timeframe": timeframe,
            "slug": slug,
            "action": action,
            "btc_price": btc_price,
            "strike": strike,
            "distance_pct": round(distance_pct, 4),
            "yes_price": yes_price,
            "no_price": no_price,
            "fair_up": fair_up,
            "fair_down": fair_down,
            "edge_yes": round(edge_yes, 4),
            "edge_no": round(edge_no, 4),
            "ss_score": ss_score,
            "ls_score": ls_score,
            "upside_trigger": upside_trigger,
            "downside_trigger": downside_trigger,
            "reasons": reasons,
        }

        with open(SIGNAL_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")

        # Stats
        if action == "BUY_YES":
            self.stats["signals_buy_yes"] += 1
        elif action == "BUY_NO":
            self.stats["signals_buy_no"] += 1
        else:
            self.stats["signals_no_trade"] += 1

        # ----- 結果照合キューに追加 (Edge >= 0.10 の場合) -----
        has_edge = edge_yes >= MIN_EDGE or edge_no >= MIN_EDGE
        if has_edge:
            # 同じslugが既にpendingにあれば追加しない
            pending_slugs = {p["slug"] for p in self._pending}
            if slug not in pending_slugs:
                # Edge方向の判定
                if edge_yes >= edge_no:
                    edge_direction = "Up"
                    best_edge = edge_yes
                else:
                    edge_direction = "Down"
                    best_edge = edge_no

                self._pending.append({
                    "slug": slug,
                    "timeframe": timeframe,
                    "action": action,
                    "edge_direction": edge_direction,
                    "best_edge": best_edge,
                    "edge_yes": round(edge_yes, 4),
                    "edge_no": round(edge_no, 4),
                    "conditions_met": action != "NO_TRADE",
                    "signal_time": datetime.now(timezone.utc).isoformat(),
                    "btc_price": btc_price,
                    "fair_up": fair_up,
                    "fair_down": fair_down,
                    "yes_price": yes_price,
                    "no_price": no_price,
                    "ss_score": ss_score,
                    "ls_score": ls_score,
                    "upside_trigger": upside_trigger,
                    "downside_trigger": downside_trigger,
                })

        # ----- Telegram通知 (全条件クリア時) -----
        if action != "NO_TRADE" and slug not in self._notified_slugs:
            self._notified_slugs.add(slug)
            direction = "UP" if action == "BUY_YES" else "DOWN"
            msg = (
                f"{'='*24}\n"
                f"  >>> SQUEEZE SIGNAL <<<\n"
                f"{'='*24}\n"
                f"[{timeframe}] {action} ({direction})\n"
                f"Edge: {edge:+.3f}\n"
                f"BTC: ${btc_price:,.0f}\n"
                f"YES: {yes_price:.2f} / NO: {no_price:.2f}\n"
                f"Fair: UP={fair_up:.3f} DOWN={fair_down:.3f}\n"
                f"SS={ss_score:.0f} LS={ls_score:.0f}\n\n"
                f">>> 観測モード（BETなし）<<<"
            )
            self.notifier.send(msg)
            logger.info(f"[Squeeze] シグナル: {action} {timeframe} edge={edge:+.3f}")

        # Edge検出だが条件不足のニアミスもログに残す
        if action == "NO_TRADE" and has_edge:
            logger.info(
                f"[Squeeze {timeframe}] Edge検出/条件不足: "
                f"Y={edge_yes:+.3f} N={edge_no:+.3f} "
                f"SS={ss_score:.0f} LS={ls_score:.0f} "
                f"trig_up={upside_trigger} trig_down={downside_trigger} "
                f"dist={distance_pct:.3f}% / {', '.join(reasons)}"
            )

        best_edge = max(edge_yes, edge_no)
        return {
            "timeframe": timeframe,
            "slug": slug,
            "action": action,
            "edge_yes": edge_yes,
            "edge_no": edge_no,
            "best_edge": best_edge,
            "yes_price": yes_price,
            "no_price": no_price,
            "ss_score": ss_score,
            "ls_score": ls_score,
            "upside_trigger": upside_trigger,
            "downside_trigger": downside_trigger,
            "distance_pct": distance_pct,
            "btc_price": btc_price,
            "fair_up": fair_up,
            "fair_down": fair_down,
        }

    # ==================================================================
    #  結果照合
    # ==================================================================
    def _check_pending_results(self):
        """解決待ちの市場をチェックし、結果が出ていれば照合してログ記録。"""
        if not self._pending:
            return

        still_pending = []
        for entry in self._pending:
            slug = entry["slug"]
            result = self._check_result_gamma(slug)

            if result is None:
                still_pending.append(entry)
                continue

            # 結果取得成功 → 照合
            correct = (entry["edge_direction"] == result)
            conditions_met = entry["conditions_met"]

            # 統計更新
            if conditions_met:
                key = "correct" if correct else "wrong"
                self._verify_stats["full_signal"][key] += 1
            key = "correct" if correct else "wrong"
            self._verify_stats["edge_only"][key] += 1

            # ログ記録
            verify_entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "slug": slug,
                "timeframe": entry["timeframe"],
                "signal_time": entry["signal_time"],
                "action": entry["action"],
                "edge_direction": entry["edge_direction"],
                "actual_result": result,
                "correct": correct,
                "conditions_met": conditions_met,
                "best_edge": entry["best_edge"],
                "edge_yes": entry["edge_yes"],
                "edge_no": entry["edge_no"],
                "btc_price": entry["btc_price"],
                "fair_up": entry["fair_up"],
                "fair_down": entry["fair_down"],
                "yes_price": entry["yes_price"],
                "no_price": entry["no_price"],
                "ss_score": entry["ss_score"],
                "ls_score": entry["ls_score"],
            }
            with open(VERIFY_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(verify_entry, ensure_ascii=False) + "\n")

            # 的中/外れをログ
            mark = "HIT" if correct else "MISS"
            cond_label = "FULL" if conditions_met else "EDGE"
            logger.info(
                f"[Squeeze 照合] {mark} ({cond_label}) "
                f"{slug} pred={entry['edge_direction']} actual={result} "
                f"edge={entry['best_edge']:+.3f}"
            )

            # 全条件クリアのシグナルは結果もTelegram通知
            if conditions_met:
                fs = self._verify_stats["full_signal"]
                total = fs["correct"] + fs["wrong"]
                rate = fs["correct"] / total * 100 if total > 0 else 0
                mark_text = ">>> HIT <<<" if correct else "xxx MISS xxx"
                msg = (
                    f"[Squeeze 結果照合]\n"
                    f"{mark_text}\n"
                    f"予測: {entry['edge_direction']} / 実際: {result}\n"
                    f"Edge: {entry['best_edge']:+.3f}\n"
                    f"{entry['timeframe']} / {slug}\n"
                    f"\n"
                    f"全条件シグナル通算: {fs['correct']}勝{fs['wrong']}敗"
                    f" ({rate:.0f}%)"
                )
                self.notifier.send(msg)

            # Edge-onlyも一定数たまったらサマリー通知
            eo = self._verify_stats["edge_only"]
            eo_total = eo["correct"] + eo["wrong"]
            if eo_total > 0 and eo_total % 10 == 0:
                eo_rate = eo["correct"] / eo_total * 100
                fs = self._verify_stats["full_signal"]
                fs_total = fs["correct"] + fs["wrong"]
                fs_rate = fs["correct"] / fs_total * 100 if fs_total > 0 else 0
                msg = (
                    f"[Squeeze 検証サマリー]\n"
                    f"{'~'*28}\n"
                    f"Edge検出 (全て):\n"
                    f"  {eo['correct']}勝 {eo['wrong']}敗"
                    f" / {eo_total}戦 ({eo_rate:.0f}%)\n"
                    f"全条件クリア:\n"
                    f"  {fs['correct']}勝 {fs['wrong']}敗"
                    f" / {fs_total}戦 ({fs_rate:.0f}%)\n"
                    f"\n"
                    f"移行基準: 全条件60%以上 & 10戦以上"
                )
                self.notifier.send(msg)

        self._pending = still_pending

    def _check_result_gamma(self, slug: str) -> str | None:
        """Gamma APIで市場結果を確認。'Up' or 'Down' or None。"""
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

            for i, price in enumerate(outcome_prices):
                if float(price) > 0.9 and i < len(outcomes):
                    return outcomes[i]  # "Up" or "Down"

            return None
        except Exception as e:
            logger.debug(f"結果確認エラー ({slug}): {e}")
            return None

    # ------------------------------------------------------------------
    def _send_periodic_report(self, signal: dict, best_eval: dict | None):
        now_utc = datetime.now(timezone.utc).strftime("%H:%M")
        btc = signal["btc_price"]
        fair_up = signal["fair_prob_up"]
        fair_down = signal["fair_prob_down"]
        ss = signal.get("ss_score", 0)
        ls = signal.get("ls_score", 0)
        triggers = signal.get("triggers", {})
        trig_up = triggers.get("upside", False)
        trig_down = triggers.get("downside", False)

        up_pct = int(fair_up * 100)
        down_pct = int(fair_down * 100)
        fair_bar = _bar(fair_up, 1.0, 10)

        ss_bar = _bar(ss, 100, 10)
        ls_bar = _bar(ls, 100, 10)

        if fair_up > 0.60:
            bias = f"UP寄り ({up_pct}%)"
        elif fair_down > 0.60:
            bias = f"DOWN寄り ({down_pct}%)"
        else:
            bias = f"中立 ({up_pct}%/{down_pct}%)"

        if best_eval:
            ey = best_eval["edge_yes"]
            en = best_eval["edge_no"]
            d = best_eval["distance_pct"]
            tf = best_eval["timeframe"]
            edge_ok_yes = ey >= MIN_EDGE
            edge_ok_no = en >= MIN_EDGE
            score_ok_ss = ss >= MIN_SQUEEZE_SCORE
            score_ok_ls = ls >= MIN_SQUEEZE_SCORE

            conditions = (
                f"  Edge:    Y{ey:+.2f} [{_check_mark(edge_ok_yes)}]"
                f"  N{en:+.2f} [{_check_mark(edge_ok_no)}]\n"
                f"  Score:   SS={ss:.0f} [{_check_mark(score_ok_ss)}]"
                f"  LS={ls:.0f} [{_check_mark(score_ok_ls)}]\n"
                f"  Trigger: UP[{_check_mark(trig_up)}]"
                f"  DOWN[{_check_mark(trig_down)}]\n"
                f"  Dist:    {d:.2f}% [{_check_mark(d < DISTANCE_THRESHOLDS.get(tf, 1.0))}]"
            )

            checks = []
            if edge_ok_yes or edge_ok_no:
                checks.append("Edge")
            if score_ok_ss or score_ok_ls:
                checks.append("Score")
            if trig_up or trig_down:
                checks.append("Trigger")
            if d < DISTANCE_THRESHOLDS.get(tf, 1.0):
                checks.append("Dist")
            progress = f"{len(checks)}/4 [{' '.join(checks)}]" if checks else "0/4"
        else:
            conditions = "  市場データなし"
            progress = "---"

        total_signals = self.stats["signals_buy_yes"] + self.stats["signals_buy_no"]

        # 検証結果サマリー
        eo = self._verify_stats["edge_only"]
        fs = self._verify_stats["full_signal"]
        eo_total = eo["correct"] + eo["wrong"]
        fs_total = fs["correct"] + fs["wrong"]
        eo_rate = eo["correct"] / eo_total * 100 if eo_total > 0 else 0
        fs_rate = fs["correct"] / fs_total * 100 if fs_total > 0 else 0

        if eo_total > 0:
            verify_line = (
                f"\n"
                f"検証結果:\n"
                f"  Edge検出: {eo['correct']}W{eo['wrong']}L ({eo_rate:.0f}%)\n"
                f"  全条件:   {fs['correct']}W{fs['wrong']}L ({fs_rate:.0f}%)"
            )
        else:
            verify_line = f"\n検証結果: データ収集中..."

        msg = (
            f"[Squeeze Monitor] {now_utc} UTC\n"
            f"{'~'*28}\n"
            f"BTC: ${btc:,.0f}\n"
            f"方向: {bias}\n"
            f"UP  [{fair_bar}] {up_pct}%\n"
            f"DOWN[{_bar(fair_down, 1.0, 10)}] {down_pct}%\n"
            f"\n"
            f"Squeeze Score:\n"
            f"  SS [{ss_bar}] {ss:.0f}/100\n"
            f"  LS [{ls_bar}] {ls:.0f}/100\n"
            f"\n"
            f"条件チェック:\n"
            f"{conditions}\n"
            f"進捗: {progress}\n"
            f"\n"
            f"通算: {self.stats['cycles']}回観測"
            f" / シグナル{total_signals}回"
            f" / 照合待ち{len(self._pending)}件"
            f"{verify_line}"
        )
        self.notifier.send(msg)

    # ------------------------------------------------------------------
    def get_stats(self) -> dict:
        eo = self._verify_stats["edge_only"]
        fs = self._verify_stats["full_signal"]
        eo_total = eo["correct"] + eo["wrong"]
        fs_total = fs["correct"] + fs["wrong"]
        return {
            "cycles": self.stats["cycles"],
            "signals_buy_yes": self.stats["signals_buy_yes"],
            "signals_buy_no": self.stats["signals_buy_no"],
            "signals_no_trade": self.stats["signals_no_trade"],
            "total_signals": self.stats["signals_buy_yes"] + self.stats["signals_buy_no"],
            "pending_verify": len(self._pending),
            "verify_edge_only": f"{eo['correct']}W{eo['wrong']}L/{eo_total}",
            "verify_full_signal": f"{fs['correct']}W{fs['wrong']}L/{fs_total}",
        }
