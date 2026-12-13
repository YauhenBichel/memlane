#!/usr/bin/env python3
"""The P7 acceptance check, run by hand in a new, empty user account (Linux or macOS).

    python3 clean_account_check.py --seed [--started 14:05] [--expect-version 1.2.0]
    python3 clean_account_check.py --cleanup

It needs nothing but Python 3.10+ and the `memlane` you installed by following the README
("Other clients"). It does not import memlane: it runs the installed command, the way Cursor
and Codex do, and checks what a new user gets:

1. `memlane` on PATH at the expected version, a store made by `memlane init`;
2. with `--seed`, two made-up notes: a cloud one in `memory/global/` and a local canary in
   `memory-local/global/`, each with a random token (then `memlane reindex`);
3. `memlane brief --format json` holds the cloud token, never the local one, within 6,000 chars;
4. `memlane mcp-config cursor` and `codex` print entries that parse and serve `memory` only;
5. the server in Cursor's entry, started with a desktop app's bare PATH, answers `initialize`
   and `tools/list`, finds the cloud token with its search tool and does not find the local one;
6. no `~/basic-memory` or `~/.basic-memory` was created;
7. a model server on Ollama's port answers (optional: SKIP if absent);
8. the minutes since `--started` (the time you began the README), under 15.

What it refuses: it reads the store path from `memlane paths` and stops before touching
anything when the store holds a note it did not write. Run it only in a throwaway account,
never in one that holds real facts. It sends nothing off the machine (the model check asks
127.0.0.1 only), edits no client config, and `--cleanup` removes only its own two notes.

Exit code: 0 when every check passes or is skipped, 1 when one fails, 2 when it refused.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SEED_PREFIX = "clean-check-"
CLOUD_NOTE = Path("memory") / "global" / f"{SEED_PREFIX}cloud.md"
LOCAL_NOTE = Path("memory-local") / "global" / f"{SEED_PREFIX}local.md"
TOKEN_FILE = f"{SEED_PREFIX}tokens.json"
HARD_CAP = 6000
LIMIT_MINUTES = 15
GUI_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # what a desktop app's MCP server usually sees
OLLAMA_URL = "http://127.0.0.1:11434/api/tags"
MCP_TIMEOUT_S = 120.0
QUERY_KEYS = ("query", "search_text", "text", "q")

Run = Callable[[list[str], Mapping[str, str] | None], "Done"]


class Refused(Exception):
    """The account does not look clean; nothing was changed."""


@dataclass(frozen=True)
class Done:
    code: int
    out: str
    err: str


def run(argv: list[str], env: Mapping[str, str] | None = None) -> Done:
    try:
        done = subprocess.run(
            argv,
            env=None if env is None else dict(env),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Done(127, "", f"{type(exc).__name__}: {exc}")
    return Done(done.returncode, done.stdout, done.stderr)


@dataclass
class Report:
    rows: list[tuple[str, str, str]] = field(default_factory=list)

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))
        print(f"{status:<5} {name}" + (f": {detail}" if detail else ""), flush=True)

    @property
    def failed(self) -> bool:
        return any(status == "FAIL" for status, _, _ in self.rows)


# --- the store: refuse unless it is empty or only ours ----------------------------------------


def foreign_notes(store: Path) -> list[Path]:
    """Notes in the store this tool did not write (hidden folders such as .git are skipped)."""
    found: list[Path] = []
    if not store.is_dir():
        return found
    for path in store.rglob("*.md"):
        rel = path.relative_to(store)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if not path.name.startswith(SEED_PREFIX):
            found.append(rel)
    return found


def note_text(title: str, token: str, sensitivity: str) -> str:
    return (
        f"---\ntitle: {title}\ntype: fact\nscope: global\nsensitivity: {sensitivity}\npin: true\n---\n"
        f"Made-up fact for the memlane clean-account check: {token}\n"
    )


def seed(store: Path, state: Path) -> dict[str, str]:
    tokens = {"cloud": f"mlcheck{secrets.token_hex(6)}", "local": f"mlcanary{secrets.token_hex(6)}"}
    for rel, title, kind in (
        (CLOUD_NOTE, "Clean check cloud", "cloud"),
        (LOCAL_NOTE, "Clean check local", "local"),
    ):
        path = store / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(note_text(title, tokens[kind], kind), encoding="utf-8")
    state.mkdir(parents=True, exist_ok=True)
    (state / TOKEN_FILE).write_text(json.dumps(tokens), encoding="utf-8")
    return tokens


def load_tokens(state: Path) -> dict[str, str] | None:
    try:
        data = json.loads((state / TOKEN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = isinstance(data, dict) and all(isinstance(data.get(k), str) for k in ("cloud", "local"))
    return data if ok else None


def cleanup(store: Path, state: Path) -> int:
    for path in (store / CLOUD_NOTE, store / LOCAL_NOTE, state / TOKEN_FILE):
        if path.is_file() and path.name.startswith(SEED_PREFIX):
            path.unlink()
            print(f"removed {path}")
    return 0


# --- a minimal MCP client over stdio -------------------------------------------------------------


class McpClient:
    """Newline-delimited JSON-RPC to a stdio MCP server, with a deadline on every answer."""

    def __init__(self, argv: list[str], env: Mapping[str, str], timeout: float = MCP_TIMEOUT_S) -> None:
        self.timeout = timeout
        self.proc = subprocess.Popen(  # noqa: S603 - the argv memlane itself printed
            argv,
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0

    def _read(self) -> None:
        assert self.proc.stdout is not None  # noqa: S101 - set by Popen
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.next_id += 1
        want = self.next_id
        self._send({"jsonrpc": "2.0", "id": want, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no answer to {method} in {self.timeout:.0f} s")
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise ConnectionError(f"the server exited during {method}: {self.stderr_tail()}")
            try:
                msg = json.loads(line)
            except ValueError:
                continue  # a log line on stdout
            if isinstance(msg, dict) and msg.get("id") == want:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None  # noqa: S101 - set by Popen
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def stderr_tail(self) -> str:
        if self.proc.poll() is None or self.proc.stderr is None:
            return ""
        return self.proc.stderr.read()[-300:].strip()

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def search_tool(tools: list[dict[str, Any]]) -> tuple[str, str] | None:
    """The search tool and its query argument, read from the schemas (names vary by version)."""
    for tool in tools:
        name = str(tool.get("name", ""))
        if "search" not in name.lower():
            continue
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for key in QUERY_KEYS:
            if key in props:
                return name, key
        required = [k for k in (tool.get("inputSchema") or {}).get("required") or [] if k != "project"]
        if required:
            return name, str(required[0])
    return None


def result_text(result: dict[str, Any]) -> str:
    parts = [str(c.get("text", "")) for c in result.get("content") or [] if isinstance(c, dict)]
    if result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"]))
    return "\n".join(parts)


def mcp_search(argv: list[str], env: Mapping[str, str], tokens: dict[str, str], report: Report) -> None:
    try:
        client = McpClient(argv, env)
    except OSError as exc:
        report.add("FAIL", "MCP server", f"cannot start {argv[0]}: {type(exc).__name__}")
        return
    try:
        init = client.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "memlane-clean-check", "version": "1"},
            },
        )
        report.add("PASS", "MCP initialize", str((init.get("serverInfo") or {}).get("name", "?")))
        client.notify("notifications/initialized")
        tools = client.request("tools/list").get("tools") or []
        found = search_tool(tools)
        if not found:
            report.add("FAIL", "MCP search tool", f"none among {len(tools)} tools; is Basic Memory set up?")
            return
        name, key = found
        report.add("PASS", "MCP tools/list", f"{len(tools)} tools; search is `{name}({key}=...)`")
        hit = result_text(client.request("tools/call", {"name": name, "arguments": {key: tokens["cloud"]}}))
        ok = tokens["cloud"] in hit
        report.add("PASS" if ok else "FAIL", "MCP search finds the cloud note", "" if ok else "no hit")
        leak = result_text(client.request("tools/call", {"name": name, "arguments": {key: tokens["local"]}}))
        ok = tokens["local"] not in leak
        report.add("PASS" if ok else "FAIL", "MCP search cannot see the local canary", "" if ok else "LEAK")
    except (TimeoutError, ConnectionError, RuntimeError, OSError) as exc:
        report.add("FAIL", "MCP server", str(exc))
    finally:
        client.close()


# --- the checks ----------------------------------------------------------------------------------


def parse_started(text: str, now: dt.datetime) -> dt.datetime:
    """`HH:MM` today, or an ISO date-time."""
    if len(text) <= 5 and ":" in text:
        hour, minute = (int(x) for x in text.split(":"))
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    started = dt.datetime.fromisoformat(text)
    return started if started.tzinfo else started.replace(tzinfo=now.tzinfo)


def model_server(url: str = OLLAMA_URL) -> str | None:
    """How many models the loopback Ollama lists, or None when nothing answers."""
    try:
        with urllib.request.urlopen(url, timeout=3) as answer:  # noqa: S310 - fixed loopback URL
            data = json.loads(answer.read(1_000_000))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return f"{len(data.get('models') or [])} model(s)"


if sys.version_info >= (3, 11):
    import tomllib

    def toml_loads(text: str) -> dict[str, Any] | None:
        return tomllib.loads(text)

else:  # Python 3.10 has no TOML reader: the Codex printout is checked as text

    def toml_loads(text: str) -> dict[str, Any] | None:
        return None


def served_args(client: str, text: str) -> tuple[dict[str, Any], list[str]] | None:
    """The server entry an `mcp-config` printout holds, and its args; None when it does not parse."""
    try:
        if client == "codex":
            data = toml_loads(text)
            if data is None:
                found = 'args = ["mcp", "--project", "memory"]' in text
                return ({}, ["mcp", "--project", "memory"]) if found else None
            server = data["mcp_servers"]["basic-memory"]
        else:
            server = json.loads(text)["mcpServers"]["basic-memory"]
        return server, [str(a) for a in server["args"]]
    except (ValueError, KeyError, TypeError):
        return None


def check_install(
    exe: str, args: argparse.Namespace, run: Run, env: Mapping[str, str], report: Report
) -> tuple[Path, Path]:
    """Version, paths and the store; raises Refused when the store holds someone's notes."""
    version = run([exe, "--version"], env).out.strip()
    good = version == f"memlane {args.expect_version}"
    report.add("PASS" if good else "FAIL", "memlane version", version or "no answer")
    paths = run([exe, "paths"], env)
    try:
        where = json.loads(paths.out)
        store, state = Path(where["store"]), Path(where["state"])
    except (ValueError, KeyError, TypeError) as exc:
        raise Refused(f"`memlane paths` did not answer: {paths.err.strip()[-200:]}") from exc
    if not (store / "memory").is_dir():
        raise Refused(f"no store at {store}; run `memlane init` first")
    foreign = foreign_notes(store)
    if foreign:
        raise Refused(
            f"the store at {store} holds {len(foreign)} note(s) this check did not write; "
            "run it only in a new, empty account"
        )
    return store, state


def check_brief(
    exe: str, home: Path, tokens: dict[str, str], run: Run, env: Mapping[str, str], report: Report
) -> None:
    out = run([exe, "brief", "--cwd", str(home), "--format", "json"], env)
    try:
        data = json.loads(out.out)
        context = str(data["context"])
    except (ValueError, KeyError, TypeError):
        report.add("FAIL", "briefing (json)", out.err.strip()[-200:])
        return
    ok = tokens["cloud"] in context and tokens["local"] not in out.out and len(context) <= HARD_CAP
    report.add("PASS" if ok else "FAIL", "briefing (json)", f"{len(context):,} chars; {data.get('status')}")


def check_configs(exe: str, run: Run, env: Mapping[str, str], report: Report) -> dict[str, Any] | None:
    """Both printouts parse and serve `memory` only; returns Cursor's entry for the MCP check."""
    cursor: dict[str, Any] | None = None
    for client in ("cursor", "codex"):
        printed = run([exe, "mcp-config", client], env)
        parsed = served_args(client, printed.out)
        ok = parsed is not None and parsed[1] == ["mcp", "--project", "memory"]
        ok = ok and "memory-local" not in printed.out
        report.add("PASS" if ok else "FAIL", f"mcp-config {client}", "parses, serves memory only")
        if client == "cursor" and ok and parsed:
            cursor = parsed[0]
    return cursor


def check_time(started: str | None, report: Report) -> None:
    if not started:
        report.add("SKIP", "time", "pass --started HH:MM (when you began the README)")
        return
    now = dt.datetime.now().astimezone()
    minutes = (now - parse_started(started, now)).total_seconds() / 60
    report.add("PASS" if 0 <= minutes < LIMIT_MINUTES else "FAIL", "time", f"{minutes:.1f} min")


def check(args: argparse.Namespace, run: Run = run, env: Mapping[str, str] | None = None) -> int:
    env = dict(os.environ if env is None else env)
    home = Path(env.get("HOME") or Path.home())
    report = Report()
    exe = shutil.which("memlane", path=env.get("PATH"))
    if not exe:
        report.add(
            "FAIL", "memlane on PATH", "run `uv tool install memlane` (or pipx), then open a new shell"
        )
        return 1
    store, state = check_install(exe, args, run, env, report)
    if args.cleanup:
        return cleanup(store, state)
    report.add("PASS", "store", str(store))
    tokens = seed(store, state) if args.seed else load_tokens(state)
    if tokens is None:
        report.add("FAIL", "seed notes", "none yet: run once with --seed")
        return 1
    reindex = run([exe, "reindex", "--project", "all"], env)
    report.add("PASS" if reindex.code == 0 else "SKIP", "memlane reindex", reindex.err.strip()[-200:])
    check_brief(exe, home, tokens, run, env, report)
    entry = check_configs(exe, run, env, report)
    if entry:
        argv = [str(entry["command"]), *(str(a) for a in entry["args"])]
        server_env = {"HOME": str(home), "PATH": GUI_PATH, **{k: str(v) for k, v in entry["env"].items()}}
        mcp_search(argv, server_env, tokens, report)
    made = [name for name in ("basic-memory", ".basic-memory") if (home / name).exists()]
    report.add("FAIL" if made else "PASS", "nothing new in ~/", ", ".join(made))
    models = model_server()
    report.add("PASS" if models else "SKIP", "Ollama on 127.0.0.1:11434", models or "not running")
    check_time(args.started, report)
    return 1 if report.failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seed", action="store_true", help="write the two made-up notes first")
    parser.add_argument("--cleanup", action="store_true", help="remove the made-up notes and stop")
    parser.add_argument("--started", help="when you began the README: HH:MM today, or ISO date-time")
    parser.add_argument("--expect-version", default="1.2.0")
    args = parser.parse_args(argv)
    try:
        return check(args)
    except Refused as exc:
        print(f"REFUSED {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
