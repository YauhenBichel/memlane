"""`memlane stats`: latencies, counts and a short "what to fix" list, from <state>/metrics.jsonl.

Everything here is read from the local metrics file, which holds counts only (see metrics.py).
The one optional network call is to llm-hops on this machine (loopback only, a short timeout), for
how often llm-harness found memory facts to send; when it cannot be reached the block says so.

The fix rules are fixed and documented (README, "Monitoring"):

- brief p95 over 200 ms: the SessionStart hook is meant to be unnoticeable.
- recall refresh p95 over 1000 ms.
- a tier with more than half of its facts beyond llm-harness's per-tier limit: they never reach the model.
- observer runs that failed.
- the review queue grew by 5 or more in the window.
- facts the secret scan held back, or notes in quarantine.
- notes waiting in an inbox.
- any command that failed (exit status not 0).
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
import urllib.parse
import urllib.request
from calendar import timegm
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from memlane import metrics
from memlane.config import Config

SCHEMA = "memlane-stats/1"
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
BRIEF_P95_MS = 200
REFRESH_P95_MS = 1000
QUEUE_GROWTH = 5
HOPS_TIMEOUT = 0.4
TIERS = ("cloud_reviewed", "cloud", "local")

HopsFetch = Callable[[Config, float], dict[str, Any]]


def parse_since(text: str) -> int:
    """'7d' -> seconds. Accepts a positive number and one of m, h, d, w."""
    match = re.fullmatch(r"(\d{1,5})([mhdw])", text.strip())
    if not match or int(match.group(1)) == 0:
        raise ValueError(f"--since wants a window like 30m, 12h, 7d or 2w, not {text!r}")
    return int(match.group(1)) * UNITS[match.group(2)]


def percentile(values: Iterable[float], pct: float) -> float | None:
    """Nearest-rank percentile; None for no values."""
    ordered = sorted(values)
    if not ordered:
        return None
    rank = max(1, -(-len(ordered) * pct // 100))  # ceil(n * pct / 100), at least 1
    return float(ordered[int(rank) - 1])


def _epoch(row: Mapping[str, Any]) -> float | None:
    ts = row.get("ts")
    if not isinstance(ts, str):
        return None
    try:
        return float(timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")))
    except ValueError:
        return None


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _counts(row: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = row.get(key)
    return value if isinstance(value, dict) else {}


def _latency(rows: list[dict[str, Any]], prev: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    now: dict[str, list[float]] = defaultdict(list)
    before: dict[str, list[float]] = defaultdict(list)
    failed: dict[str, int] = defaultdict(int)
    for row in rows:
        now[str(row.get("cmd"))].append(_num(row.get("ms")))
        if row.get("exit") != 0:
            failed[str(row.get("cmd"))] += 1
    for row in prev:
        before[str(row.get("cmd"))].append(_num(row.get("ms")))
    out = {}
    for cmd in sorted(now):
        p95 = percentile(now[cmd], 95)
        prev95 = percentile(before.get(cmd, []), 95)
        out[cmd] = {
            "runs": len(now[cmd]),
            "failed": failed.get(cmd, 0),
            "p50_ms": percentile(now[cmd], 50),
            "p95_ms": p95,
            "prev_p95_ms": prev95,
            "trend": _trend(p95, prev95),
        }
    return out


def _trend(now: float | None, before: float | None) -> str:
    if now is None or before is None or before <= 0:
        return "new"
    ratio = now / before
    return "slower" if ratio > 1.25 else "faster" if ratio < 0.8 else "steady"


def _refresh(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total: list[float] = []
    per_scope: dict[str, list[float]] = defaultdict(list)
    scanned = cached = flagged = held_back = 0.0
    for row in rows:
        refresh = _counts(row, "refresh")
        if not refresh:
            continue
        total.append(_num(refresh.get("ms")))
        scanned += _num(refresh.get("scanned"))
        cached += _num(refresh.get("cached"))
        for name, values in _counts(row, "scopes").items():
            if isinstance(values, dict) and "ms" in values:
                per_scope[name].append(_num(values.get("ms")))
    last = _last(rows, lambda r: bool(_counts(r, "refresh")))
    if last is not None:
        flagged = _num(_counts(last, "refresh").get("flagged"))
        held_back = _num(_counts(last, "refresh").get("held_back"))
    looked = scanned + cached
    return {
        "runs": len(total),
        "p50_ms": percentile(total, 50),
        "p95_ms": percentile(total, 95),
        "scan_cache": {
            "hits": int(cached),
            "misses": int(scanned),
            "hit_rate": round(cached / looked, 3) if looked else None,
        },
        "flagged_latest": int(flagged),
        "held_back_latest": int(held_back),
        "scopes": {
            name: {"runs": len(v), "p50_ms": percentile(v, 50), "p95_ms": percentile(v, 95)}
            for name, v in sorted(per_scope.items())
        },
    }


def _last(rows: list[dict[str, Any]], keep: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    for index in range(len(rows) - 1, -1, -1):
        row: dict[str, Any] = rows[index]
        if keep(row):
            return row
    return None


def _tiers(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """The latest tier counts each scope was refreshed with."""
    latest: dict[str, dict[str, int]] = {}
    for row in rows:
        for name, values in _counts(row, "scopes").items():
            if not isinstance(values, dict) or not any(k.endswith("_facts") for k in values):
                continue
            entry = {
                k: int(_num(values.get(k))) for k in values if k.split("_")[-1] in ("facts", "chars", "cut")
            }
            entry.pop("brief_facts", None)
            for tier in TIERS:  # derived, not logged: the facts that reach the model
                if f"{tier}_facts" in entry:
                    entry[f"{tier}_fit"] = max(0, entry[f"{tier}_facts"] - entry.get(f"{tier}_cut", 0))
            if entry:
                latest[name] = entry
    return dict(sorted(latest.items()))


def _notes(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    """Per scope, the newest run's `key` count: `notes` (recall refresh) or `store_notes` (doctor)."""
    last = _last(rows, lambda r: any(isinstance(v, dict) and key in v for v in _counts(r, "scopes").values()))
    if last is None:
        return {}
    return {
        name: int(_num(values.get(key)))
        for name, values in sorted(_counts(last, "scopes").items())
        if isinstance(values, dict) and key in values
    }


def _observer(rows: list[dict[str, Any]]) -> dict[str, Any]:
    sums = {"runs": 0, "ok": 0, "skipped": 0, "failed": 0, "proposed": 0}
    statuses: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.get("cmd") != "observe.pending":
            continue
        sums["runs"] += 1
        statuses[str(row.get("status"))] += 1
        n = _counts(row, "n")
        for key in ("ok", "skipped", "failed", "proposed"):
            sums[key] += int(_num(n.get(key)))
    last = _last(rows, lambda r: "observe_pending" in _counts(r, "n") or "pending" in _counts(r, "n"))
    pending = None
    if last is not None:
        n = _counts(last, "n")
        pending = int(_num(n.get("observe_pending", n.get("pending"))))
    return {**sums, "statuses": dict(sorted(statuses.items())), "pending_latest": pending}


def _gauges(rows: list[dict[str, Any]]) -> dict[str, Any]:
    with_queue = [r for r in rows if "review_queue" in _counts(r, "n")]
    out: dict[str, Any] = {
        "review_queue_first": int(_num(_counts(with_queue[0], "n")["review_queue"])) if with_queue else None,
        "review_queue_latest": int(_num(_counts(with_queue[-1], "n")["review_queue"]))
        if with_queue
        else None,
    }
    for key in ("inbox", "quarantined", "observe_skipped", "review_open"):
        out[f"{key}_latest"] = _latest(rows, key)
    return out


def _latest(rows: list[dict[str, Any]], key: str) -> int | None:
    """The newest value of the count `key`, or None when no run in the window recorded it."""
    for index in range(len(rows) - 1, -1, -1):
        n = _counts(rows[index], "n")
        if key in n:
            return int(_num(n[key]))
    return None


def compute(
    cfg: Config, window_s: int, hops: HopsFetch | None = None, now: float | None = None
) -> dict[str, Any]:
    """The whole report, as plain data (the JSON format prints exactly this)."""
    now = time.time() if now is None else now
    all_rows, bad = metrics.read(cfg)
    stamped = [(t, r) for r in all_rows if (t := _epoch(r)) is not None]
    rows = [r for t, r in stamped if t >= now - window_s]
    prev = [r for t, r in stamped if now - 2 * window_s <= t < now - window_s]
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "window_s": window_s,
        "metrics": {
            "enabled": cfg.metrics.enabled,
            "file_exists": cfg.metrics_file.exists(),
            "rows": len(rows),
            "unreadable_lines": bad,
        },
        "commands": _latency(rows, prev),
        "refresh": _refresh(rows),
        "tiers": _tiers(rows),
        "tier_chars": cfg.metrics.tier_chars,
        "notes": _notes(rows, "notes"),
        "store_notes": _notes(rows, "store_notes"),
        "observer": _observer(rows),
        "gauges": _gauges(rows),
    }
    report["hops"] = _hops(cfg, now - window_s, hops)
    report["fix"] = fixes(report)
    return report


def _hops(cfg: Config, since: float, hops: HopsFetch | None) -> dict[str, Any]:
    if hops is None or not cfg.metrics.hops_url:
        return {"status": "off"}
    try:
        return hops(cfg, since)
    except Exception as exc:  # noqa: BLE001 - the report must not depend on llm-hops
        return {"status": "unavailable", "reason": type(exc).__name__}


def fixes(report: Mapping[str, Any]) -> list[str]:
    """The fixed rules, in a fixed order (see the module docstring)."""
    out: list[str] = []
    commands = report["commands"]
    brief = commands.get("brief", {})
    if (brief.get("p95_ms") or 0) > BRIEF_P95_MS:
        out.append(
            f"brief p95 is {brief['p95_ms']:.0f} ms (over {BRIEF_P95_MS} ms): the session start waits on it"
        )
    refresh = report["refresh"]
    if (refresh.get("p95_ms") or 0) > REFRESH_P95_MS:
        out.append(f"recall refresh p95 is {refresh['p95_ms']:.0f} ms (over {REFRESH_P95_MS} ms)")
    for scope, values in report["tiers"].items():
        for tier in TIERS:
            facts, cut = values.get(f"{tier}_facts", 0), values.get(f"{tier}_cut", 0)
            if facts and cut * 2 > facts:
                out.append(
                    f"{scope}: {cut} of {facts} {tier} facts are past llm-harness's "
                    f"{report['tier_chars']}-char limit and never reach the model; review or rescope them"
                )
    observer = report["observer"]
    if observer["failed"]:
        out.append(f"the observer failed {observer['failed']} time(s); see `memlane doctor`")
    gauges = report["gauges"]
    first, latest = gauges["review_queue_first"], gauges["review_queue_latest"]
    if first is not None and latest is not None and latest - first >= QUEUE_GROWTH:
        out.append(f"the review queue grew from {first} to {latest}: run `memlane review propose`")
    if refresh["held_back_latest"] or refresh["flagged_latest"]:
        out.append(
            f"the secret scan holds back {refresh['flagged_latest']} fact(s): run `memlane scan` and fix them"
        )
    if gauges["quarantined_latest"]:
        out.append(f"{gauges['quarantined_latest']} note(s) in quarantine: see `memlane doctor`")
    if gauges["inbox_latest"]:
        out.append(f"{gauges['inbox_latest']} note(s) wait in an inbox")
    for cmd, values in commands.items():
        if values["failed"]:
            out.append(f"{cmd} failed {values['failed']} of {values['runs']} run(s)")
    return out


# --- llm-hops (optional) ------------------------------------------------------------------------


def _loopback(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def fetch_hops(cfg: Config, since: float, timeout: float = HOPS_TIMEOUT) -> dict[str, Any]:
    """How many llm-harness requests carried memory facts, and their p95, from llm-hops on this machine."""
    base = cfg.metrics.hops_url.rstrip("/")
    if not _loopback(base):
        return {"status": "unavailable", "reason": "hops_url is not a loopback address"}
    query = urllib.parse.urlencode({"service": "harness", "since": int(since * 1000), "limit": 5000})
    request = urllib.request.Request(f"{base}/api/v1/traces?{query}")  # noqa: S310 - loopback http(s) only
    token = os.environ.get("LLM_HOPS_TOKEN", "")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - checked above
        body = json.loads(response.read(8_000_000))
    return summarise_hops(body)


def summarise_hops(body: Any) -> dict[str, Any]:
    traces = body.get("traces", body) if isinstance(body, dict) else body
    if not isinstance(traces, list):
        return {"status": "unavailable", "reason": "unexpected reply"}
    with_memory = [
        t
        for t in traces
        if isinstance(t, dict) and isinstance(t.get("attrs"), dict) and "memory" in t["attrs"]
    ]
    if not with_memory:
        return {
            "status": "unavailable",
            "reason": "llm-hops does not list the memory attribute",
            "requests": len(traces),
        }
    hits = [t for t in with_memory if _num(t["attrs"]["memory"]) > 0]
    durations = [_num(t.get("duration_ms")) for t in hits]
    return {
        "status": "ok",
        "requests": len(with_memory),
        "memory_hits": len(hits),
        "hit_p95_ms": percentile(durations, 95),
    }


# --- text ---------------------------------------------------------------------------------------


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f} ms"


def render(report: Mapping[str, Any]) -> str:
    lines = [f"memlane stats, last {_window(report['window_s'])} ({report['metrics']['rows']} run(s))"]
    if not report["metrics"]["enabled"]:
        lines.append("metrics are off ([metrics] enabled = false or MEMLANE_METRICS=0)")
    if report["metrics"]["unreadable_lines"]:
        lines.append(f"{report['metrics']['unreadable_lines']} unreadable line(s) skipped")
    lines.append("")
    lines.append(f"{'command':<17} {'runs':>5} {'fail':>5} {'p50':>9} {'p95':>9} {'prev p95':>9}  trend")
    for cmd, v in report["commands"].items():
        lines.append(
            f"{cmd:<17} {v['runs']:>5} {v['failed']:>5} {_ms(v['p50_ms']):>9} {_ms(v['p95_ms']):>9} "
            f"{_ms(v['prev_p95_ms']):>9}  {v['trend']}"
        )
    refresh = report["refresh"]
    if refresh["runs"]:
        cache = refresh["scan_cache"]
        rate = "-" if cache["hit_rate"] is None else f"{cache['hit_rate']:.0%}"
        lines += [
            "",
            f"recall refresh: {refresh['runs']} run(s), "
            f"p50 {_ms(refresh['p50_ms'])}, p95 {_ms(refresh['p95_ms'])}; "
            f"scan cache {cache['hits']} hit(s), {cache['misses']} miss(es) ({rate})",
        ]
        for name, v in refresh["scopes"].items():
            lines.append(f"  {name:<24} p50 {_ms(v['p50_ms']):>8}  p95 {_ms(v['p95_ms']):>8}")
    if report["tiers"]:
        lines += [
            "",
            f"tiers (latest refresh; facts/chars, fit = reach the model within llm-harness's "
            f"{report['tier_chars']}-char limit, cut = past it):",
        ]
        for name, v in report["tiers"].items():
            parts = [
                f"{tier} {v.get(f'{tier}_facts', 0)}/{v.get(f'{tier}_chars', 0)}c "
                f"fit {v.get(f'{tier}_fit', 0)} "
                f"cut {v.get(f'{tier}_cut', 0)}"
                for tier in TIERS
            ]
            lines.append(f"  {name:<24} " + ", ".join(parts))
    if report["notes"]:
        lines += [
            "",
            "facts per scope (refresh): " + ", ".join(f"{k} {v}" for k, v in report["notes"].items()),
        ]
    if report["store_notes"]:
        lines.append(
            "notes per scope (doctor): " + ", ".join(f"{k} {v}" for k, v in report["store_notes"].items())
        )
    obs = report["observer"]
    if obs["runs"]:
        lines += [
            "",
            f"observer: {obs['runs']} run(s), {obs['ok']} ok, "
            f"{obs['skipped']} skipped, {obs['failed']} failed, "
            f"{obs['proposed']} proposed; pending now {obs['pending_latest']}",
        ]
    g = {k: "-" if v is None else v for k, v in report["gauges"].items()}
    lines += [
        "",
        f"review queue {g['review_queue_first']} -> {g['review_queue_latest']}; inbox {g['inbox_latest']}; "
        f"quarantined {g['quarantined_latest']}; flagged {refresh['flagged_latest']}",
    ]
    hops = report["hops"]
    if hops["status"] == "ok":
        lines.append(
            f"llm-hops: {hops['memory_hits']} of {hops['requests']} request(s) carried memory, "
            f"p95 {_ms(hops['hit_p95_ms'])}"
        )
    else:
        lines.append(f"llm-hops: {hops['status']}" + (f" ({hops['reason']})" if hops.get("reason") else ""))
    lines += ["", "what to fix:"] + ([f"- {f}" for f in report["fix"]] or ["- nothing"])
    return "\n".join(lines) + "\n"


def _window(seconds: int) -> str:
    for unit in ("d", "h", "m"):
        if seconds % UNITS[unit] == 0:
            return f"{seconds // UNITS[unit]}{unit}"
    return f"{seconds}s"
