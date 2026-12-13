"""tools/clean_account_check.py: refuses a used store, and its MCP check catches a leak.

Every store, token and server here is made up and lives under tmp_path; no real `bm`, model or
client is involved.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import pytest

from memlane import clients

TOOL = Path(__file__).resolve().parent.parent / "tools" / "clean_account_check.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("clean_account_check", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["clean_account_check"] = module
    spec.loader.exec_module(module)
    return module


cac = _load()

# A stdio MCP server with one search tool over two made-up notes. LEAK=1 makes it return
# every note for every query, as a server that indexed memory-local would.
FAKE_SERVER = """
import json, os, sys
notes = json.loads(os.environ["FAKE_NOTES"])
leak = os.environ.get("LEAK") == "1"
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    m = msg["method"]
    if m == "initialize":
        res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif m == "tools/list":
        res = {"tools": [
            {"name": "read_note", "inputSchema": {"properties": {"identifier": {}}}},
            {"name": "search_notes", "inputSchema": {"properties": {"query": {}, "project": {}}}},
        ]}
    elif m == "tools/call":
        q = msg["params"]["arguments"]["query"]
        hits = [n for n in notes if leak or (q in n["text"] and n["project"] == "memory")]
        res = {"content": [{"type": "text", "text": json.dumps(hits)}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601}}), flush=True)
        continue
    print("a log line, not JSON", flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
"""

TOKENS = {"cloud": "mlcheckaaaa1111", "local": "mlcanarybbbb2222"}
NOTES = [
    {"project": "memory", "text": f"fact {TOKENS['cloud']}"},
    {"project": "memory-local", "text": f"private {TOKENS['local']}"},
]


def _server(tmp_path: Path) -> Path:
    """An executable fake server; it ignores its arguments, so it can stand in for `memlane mcp ...`."""
    script = tmp_path / "fake_mcp.py"
    script.write_text(f"#!{sys.executable}\n{FAKE_SERVER}", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _env(leak: bool) -> dict[str, str]:
    return {"FAKE_NOTES": json.dumps(NOTES), "LEAK": "1" if leak else "0", "PATH": "/usr/bin:/bin"}


def test_mcp_search_passes_on_a_locked_server(tmp_path: Path) -> None:
    report = cac.Report()
    cac.mcp_search([sys.executable, str(_server(tmp_path))], _env(False), TOKENS, report)
    assert [s for s, _, _ in report.rows] == ["PASS"] * 4
    assert "search_notes(query=...)" in report.rows[1][2]


def test_mcp_search_fails_on_a_leak(tmp_path: Path) -> None:
    report = cac.Report()
    cac.mcp_search([sys.executable, str(_server(tmp_path))], _env(True), TOKENS, report)
    assert report.failed
    assert ("FAIL", "MCP search cannot see the local canary", "LEAK") in report.rows


def test_mcp_search_reports_a_dead_server(tmp_path: Path) -> None:
    report = cac.Report()
    cac.mcp_search([sys.executable, "-c", "import sys; sys.exit(1)"], {"PATH": "/usr/bin"}, TOKENS, report)
    assert report.rows[-1][0] == "FAIL" and report.rows[-1][1] == "MCP server"


def test_search_tool_is_read_from_the_schemas() -> None:
    assert cac.search_tool([{"name": "read"}, {"name": "x_search", "inputSchema": {"required": ["q2"]}}]) == (
        "x_search",
        "q2",
    )
    assert cac.search_tool([{"name": "bm_search", "inputSchema": {"properties": {"search_text": {}}}}]) == (
        "bm_search",
        "search_text",
    )
    assert cac.search_tool([{"name": "read_note"}]) is None


def _store(tmp_path: Path) -> Path:
    store = tmp_path / "store"
    (store / "memory" / "global").mkdir(parents=True)
    (store / "memory" / ".git").mkdir()
    (store / "memory" / ".git" / "HEAD.md").write_text("x", encoding="utf-8")
    return store


def test_foreign_notes_skip_seeds_and_hidden_folders(tmp_path: Path) -> None:
    store = _store(tmp_path)
    cac.seed(store, tmp_path / "state")
    assert cac.foreign_notes(store) == []
    (store / "memory" / "global" / "mine.md").write_text("a real-looking fact", encoding="utf-8")
    assert cac.foreign_notes(store) == [Path("memory/global/mine.md")]


def test_seed_and_cleanup_touch_only_their_own_files(tmp_path: Path) -> None:
    store, state = _store(tmp_path), tmp_path / "state"
    tokens = cac.seed(store, state)
    assert cac.load_tokens(state) == tokens
    cloud = (store / cac.CLOUD_NOTE).read_text(encoding="utf-8")
    local = (store / cac.LOCAL_NOTE).read_text(encoding="utf-8")
    assert "sensitivity: cloud" in cloud and tokens["cloud"] in cloud
    assert "sensitivity: local" in local and tokens["local"] in local
    other = state / "keep.json"
    other.write_text("{}", encoding="utf-8")
    cac.cleanup(store, state)
    assert not (store / cac.CLOUD_NOTE).exists() and not (store / cac.LOCAL_NOTE).exists()
    assert cac.load_tokens(state) is None and other.exists()


def test_served_args_reads_what_mcp_config_prints() -> None:
    entry = clients.entry("/opt/tools/bin/memlane", {})
    for name in ("cursor", "codex", "claude-desktop"):
        parsed = cac.served_args(name, clients.render(clients.CLIENTS[name], entry))
        assert parsed is not None and parsed[1] == ["mcp", "--project", "memory"]
    assert cac.served_args("cursor", "not json") is None


def test_parse_started() -> None:
    now = dt.datetime(2026, 12, 13, 14, 20, tzinfo=dt.timezone.utc)
    assert cac.parse_started("14:05", now) == now.replace(minute=5)
    assert cac.parse_started("2026-12-13T14:00:00", now) == now.replace(minute=0)


# --- the whole check, with a fake `memlane` -----------------------------------------------------


class FakeMemlane:
    """Answers the CLI calls the check makes, from a made-up store."""

    def __init__(self, tmp_path: Path, store: Path, server: Path, leak_in_brief: bool = False) -> None:
        self.store, self.state = store, tmp_path / "state"
        self.server, self.leak_in_brief = server, leak_in_brief
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], env: Mapping[str, str] | None = None) -> object:
        self.calls.append(argv[1:])
        sub = argv[1]
        if sub == "--version":
            return cac.Done(0, "memlane 1.0.0\n", "")
        if sub == "paths":
            return cac.Done(0, json.dumps({"store": str(self.store), "state": str(self.state)}), "")
        if sub == "reindex":
            return cac.Done(1, "", "memlane: Basic Memory is not installed; nothing to re-index")
        if sub == "brief":
            tokens = cac.load_tokens(self.state)
            text = tokens["cloud"] + (tokens["local"] if self.leak_in_brief else "")
            return cac.Done(0, json.dumps({"context": text, "status": "[memlane] 1 facts"}), "")
        if sub == "mcp-config":  # the real printout, with the fake server as the command
            return cac.Done(
                0, clients.render(clients.CLIENTS[argv[2]], clients.entry(str(self.server), {})), ""
            )
        raise AssertionError(argv)


def _bin(tmp_path: Path) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "memlane"
    exe.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(bindir)


def _args(**kw: object) -> argparse.Namespace:
    base: dict[str, object] = {"seed": True, "cleanup": False, "started": None, "expect_version": "1.0.0"}
    return argparse.Namespace(**{**base, **kw})


@pytest.fixture
def quiet_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cac, "model_server", lambda url=cac.OLLAMA_URL: None)


def test_check_refuses_a_store_with_real_notes(tmp_path: Path, quiet_model: None) -> None:
    store = _store(tmp_path)
    (store / "memory" / "global" / "someone.md").write_text("x", encoding="utf-8")
    fake = FakeMemlane(tmp_path, store, _server(tmp_path))
    env = {"PATH": _bin(tmp_path), "HOME": str(tmp_path / "home")}
    with pytest.raises(cac.Refused):
        cac.check(_args(), run=fake, env=env)
    assert not (store / cac.CLOUD_NOTE).exists()
    assert ["brief"] not in [c[:1] for c in fake.calls]


def test_check_passes_end_to_end(tmp_path: Path, quiet_model: None, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    server = _server(tmp_path)
    fake = FakeMemlane(tmp_path, store, server)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": _bin(tmp_path), "HOME": str(home)}
    # The fake server needs its notes, keyed to the tokens the check seeds.
    real_search = cac.mcp_search

    def search(
        argv: list[str], server_env: Mapping[str, str], tokens: dict[str, str], report: object
    ) -> None:
        notes = [
            {"project": "memory", "text": tokens["cloud"]},
            {"project": "memory-local", "text": tokens["local"]},
        ]
        real_search(argv, {**server_env, "FAKE_NOTES": json.dumps(notes)}, tokens, report)

    monkeypatch.setattr(cac, "mcp_search", search)
    assert cac.check(_args(started=None), run=fake, env=env) == 0
    (home / ".basic-memory").mkdir()
    assert cac.check(_args(seed=False), run=fake, env=env) == 1  # something was made in ~/


def test_check_fails_when_the_briefing_leaks(tmp_path: Path, quiet_model: None) -> None:
    store = _store(tmp_path)
    fake = FakeMemlane(tmp_path, store, tmp_path / "missing.py", leak_in_brief=True)
    home = tmp_path / "home"
    home.mkdir()
    assert cac.check(_args(), run=fake, env={"PATH": _bin(tmp_path), "HOME": str(home)}) == 1


def test_check_without_memlane(tmp_path: Path) -> None:
    assert cac.check(_args(), env={"PATH": str(tmp_path), "HOME": str(tmp_path)}) == 1
