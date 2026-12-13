"""memlane stats over made-up metrics lines; llm-hops is a fake server on 127.0.0.1 or absent."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from memlane import cli, metrics, stats
from memlane.config import Config

_fetch = stats.fetch_hops  # the real one, taken before conftest swaps it out for every test
NOW = 1_800_000_000.0
DAY = 86400


def _ts(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds_ago))


def _row(cmd: str, ms: float, ago: float = 60, exit_code: int = 0, **extra: Any) -> dict[str, Any]:
    return {
        "v": 1,
        "ts": _ts(ago),
        "memlane": "1.1.0",
        "cmd": cmd,
        "ms": ms,
        "exit": exit_code,
        "status": "ok",
        **extra,
    }


def _write(cfg: Config, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        assert metrics.write(cfg.metrics_file, row, cfg.metrics.max_bytes)


def test_parse_since() -> None:
    assert stats.parse_since("7d") == 7 * DAY
    assert stats.parse_since("30m") == 1800
    assert stats.parse_since("2w") == 14 * DAY
    for bad in ("", "7", "0d", "7y", "-1d", "1.5h"):
        with pytest.raises(ValueError):
            stats.parse_since(bad)


def test_percentile_nearest_rank() -> None:
    values = list(range(1, 101))
    assert stats.percentile(values, 50) == 50
    assert stats.percentile(values, 95) == 95
    assert stats.percentile([7], 95) == 7
    assert stats.percentile([], 50) is None


def test_quiet_store_has_nothing_to_fix(cfg: Config) -> None:
    _write(cfg, [_row("brief", 40, ago=i * 60) for i in range(20)])
    report = stats.compute(cfg, DAY, now=NOW)
    assert report["schema"] == "memlane-stats/1"
    assert report["commands"]["brief"]["runs"] == 20
    assert report["fix"] == []
    assert "- nothing" in stats.render(report)


def test_window_and_trend(cfg: Config) -> None:
    rows = [_row("brief", 40, ago=DAY + 3600) for _ in range(10)]  # the window before
    rows += [_row("brief", 100, ago=3600) for _ in range(10)]
    rows += [_row("brief", 9999, ago=5 * DAY)]  # outside both windows
    _write(cfg, rows)
    brief = stats.compute(cfg, DAY, now=NOW)["commands"]["brief"]
    assert brief["runs"] == 10
    assert brief["p95_ms"] == 100 and brief["prev_p95_ms"] == 40
    assert brief["trend"] == "slower"


def test_every_fix_rule(cfg: Config) -> None:
    tiers = {"cloud_facts": 10, "cloud_chars": 5000, "cloud_cut": 6, "local_facts": 4, "local_cut": 1}
    rows = [_row("brief", 300) for _ in range(5)]
    rows += [
        _row(
            "recall.refresh",
            1500,
            refresh={"ms": 1400, "scanned": 3, "cached": 9, "flagged": 2, "held_back": 2},
            scopes={"shop": {"ms": 700, **tiers}},
            n={"review_queue": 1, "inbox": 0, "quarantined": 0},
            ago=3000,
        ),
        _row("observe.pending", 50, n={"ok": 1, "failed": 1, "skipped": 0, "pending": 2}),
        _row("review.show", 10, n={"review_queue": 8, "inbox": 3, "quarantined": 1}, ago=30),
        _row("doctor", 20, exit_code=1, ago=10),
    ]
    _write(cfg, rows)
    report = stats.compute(cfg, DAY, now=NOW)
    fix = "\n".join(report["fix"])
    assert "brief p95 is 300 ms" in fix
    assert "recall refresh p95 is 1400 ms" in fix
    assert "shop: 6 of 10 cloud facts" in fix and "local facts" not in fix
    assert "observer failed 1" in fix
    assert "review queue grew from 1 to 8" in fix
    assert "holds back 2 fact(s)" in fix
    assert "1 note(s) in quarantine" in fix
    assert "3 note(s) wait in an inbox" in fix
    assert "doctor failed 1 of 1" in fix
    assert report["refresh"]["scan_cache"] == {"hits": 9, "misses": 3, "hit_rate": 0.75}
    assert report["observer"]["pending_latest"] == 2
    assert report["tiers"]["shop"]["cloud_cut"] == 6
    text = stats.render(report)
    assert "what to fix:" in text and "- brief p95" in text


def test_bad_lines_are_counted_not_fatal(cfg: Config) -> None:
    _write(cfg, [_row("brief", 10)])
    with cfg.metrics_file.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
    report = stats.compute(cfg, DAY, now=NOW)
    assert report["metrics"]["unreadable_lines"] == 1
    assert report["commands"]["brief"]["runs"] == 1


def test_cli_text_and_json(cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
    now = time.time()
    _write(cfg, [_row("brief", 10, ago=NOW - now + 5)])  # five seconds ago, in real time
    assert cli.main(["stats", "--no-hops", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "memlane-stats/1" and data["hops"] == {"status": "off"}
    assert data["commands"]["brief"]["runs"] == 1
    assert cli.main(["stats", "--since", "12h", "--no-hops"]) == 0
    assert "last 12h" in capsys.readouterr().out
    assert cli.main(["stats", "--since", "soon"]) == 2


# --- llm-hops -----------------------------------------------------------------------------------


class _Hops(BaseHTTPRequestHandler):
    body: bytes = b"[]"
    delay = 0.0
    seen: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 - the http.server name
        _Hops.seen.append(f"{self.path} {self.headers.get('Authorization')}")
        time.sleep(_Hops.delay)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(_Hops.body)
        except OSError:  # the client gave up first
            pass

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def hops_server() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Hops)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Hops.seen, _Hops.delay, _Hops.body = [], 0.0, b"[]"
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _hops_cfg(cfg: Config, url: str) -> Config:
    return replace(cfg, metrics=replace(cfg.metrics, hops_url=url))


def test_hops_memory_hits(cfg: Config, hops_server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_HOPS_TOKEN", "made-up-token")
    traces = [
        {"attrs": {"memory": 3}, "duration_ms": 900},
        {"attrs": {"memory": 0}, "duration_ms": 100},
        {"attrs": {"memory": 1}, "duration_ms": 1200},
    ]
    _Hops.body = json.dumps({"traces": traces}).encode()
    out = _fetch(_hops_cfg(cfg, hops_server), NOW - DAY)
    assert out == {"status": "ok", "requests": 3, "memory_hits": 2, "hit_p95_ms": 1200.0}
    assert "service=harness" in _Hops.seen[0] and f"since={int((NOW - DAY) * 1000)}" in _Hops.seen[0]
    assert _Hops.seen[0].endswith("Bearer made-up-token")


def test_hops_without_the_memory_attribute(cfg: Config, hops_server: str) -> None:
    _Hops.body = json.dumps([{"attrs": {"model": "m"}, "duration_ms": 5}]).encode()
    out = _fetch(_hops_cfg(cfg, hops_server), NOW)
    assert out["status"] == "unavailable" and "memory attribute" in out["reason"]


def test_hops_slow_or_absent_is_unavailable_fast(cfg: Config, hops_server: str) -> None:
    _Hops.delay = 1.0
    start = time.perf_counter()
    report = stats.compute(
        _hops_cfg(cfg, hops_server), DAY, hops=lambda c, s: _fetch(c, s, timeout=0.2), now=NOW
    )
    assert time.perf_counter() - start < 0.9
    assert report["hops"]["status"] == "unavailable"
    closed = _hops_cfg(cfg, f"http://127.0.0.1:{_free_port()}")
    assert stats.compute(closed, DAY, hops=_fetch, now=NOW)["hops"]["status"] == "unavailable"


def test_hops_only_on_loopback(cfg: Config) -> None:
    for url in ("http://192.0.2.1:11602", "http://example.invalid", "ftp://127.0.0.1"):
        out = _fetch(_hops_cfg(cfg, url), NOW)
        assert out["status"] == "unavailable" and "loopback" in out["reason"]
    assert stats.compute(_hops_cfg(cfg, ""), DAY, hops=_fetch, now=NOW)["hops"] == {"status": "off"}
