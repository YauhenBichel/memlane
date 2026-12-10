"""bin/memlane-run, the plugin's launcher, run as Claude Code runs it: a subprocess on python3."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "bin" / "memlane-run"


def _run(args: list[str], env: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LAUNCHER), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


@pytest.fixture
def bare(tmp_path: Path) -> dict[str, str]:
    """No memlane anywhere: an empty PATH and an empty HOME."""
    home = tmp_path / "empty-home"
    home.mkdir()
    return {"HOME": str(home), "PATH": str(tmp_path / "nothing")}


def _fake_memlane(tmp_path: Path, spec: object, code: int = 0) -> str:
    exe = tmp_path / "fake-memlane"
    exe.write_text(
        f"#!{sys.executable}\nimport sys\nprint({json.dumps(json.dumps(spec))})\nsys.exit({code})\n"
    )
    exe.chmod(0o755)
    return str(exe)


def test_hook_without_memlane_exits_0(bare: dict[str, str]) -> None:
    done = _run(["brief", "--hook"], bare, "{}")
    assert done.returncode == 0
    assert "not installed" in json.loads(done.stdout)["systemMessage"]


@pytest.mark.parametrize(
    "args", [["observe", "--mark", "--hook"], ["observe", "--pending", "--detach", "--hook"]]
)
def test_observe_hooks_without_memlane_are_quiet(bare: dict[str, str], args: list[str]) -> None:
    done = _run(args, bare, "{}")
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"suppressOutput": True}


def test_observe_without_hook_and_memlane_fails(bare: dict[str, str]) -> None:
    assert _run(["observe", "--pending"], bare).returncode == 1


def test_hooks_run_the_observer(tmp_path: Path) -> None:
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    start = [h["command"] for h in hooks["SessionStart"][0]["hooks"]]
    assert "observe --pending --detach --hook" in start[1]
    (end,) = [h["command"] for group in hooks["SessionEnd"] for h in group["hooks"]]
    assert "bin/memlane-run" in end and "observe --mark --hook" in end


def _talk(args: list[str], env: dict[str, str]) -> list[dict]:  # type: ignore[type-arg]
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bm_search"}},
    ]
    done = _run(args, env, "".join(json.dumps(m) + "\n" for m in msgs))
    assert done.returncode == 0, done.stderr
    return [json.loads(line) for line in done.stdout.splitlines()]


def test_mcp_without_memlane_serves_no_tools(bare: dict[str, str]) -> None:
    replies = _talk(["mcp"], bare)
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[1]["result"] == {"tools": []}
    assert "error" in replies[2]


def test_mcp_not_set_up_serves_no_tools(bare: dict[str, str], tmp_path: Path) -> None:
    env = dict(
        bare, MEMLANE_BIN=_fake_memlane(tmp_path, {"argv": None, "fatal": False, "reason": "not set up"})
    )
    replies = _talk(["mcp"], env)
    assert replies[0]["result"]["instructions"] == "not set up"


def test_mcp_fails_closed_on_a_bad_config(bare: dict[str, str], tmp_path: Path) -> None:
    spec = {"argv": None, "fatal": True, "reason": "lists memory-local as well"}
    env = dict(bare, MEMLANE_BIN=_fake_memlane(tmp_path, spec, code=1))
    done = _run(["mcp"], env, "")
    assert done.returncode == 1
    assert "memory-local" in done.stderr
    assert done.stdout == ""


def test_mcp_fails_closed_when_memlane_breaks(bare: dict[str, str], tmp_path: Path) -> None:
    exe = tmp_path / "broken"
    exe.write_text("#!/bin/sh\necho 'memlane: bad config' >&2\nexit 2\n")
    exe.chmod(0o755)
    done = _run(["mcp"], dict(bare, MEMLANE_BIN=str(exe)), "")
    assert done.returncode == 1


def test_mcp_execs_the_command_with_its_env(bare: dict[str, str], tmp_path: Path) -> None:
    probe = tmp_path / "probe"
    probe.write_text(
        f"#!{sys.executable}\nimport os, json\nprint(json.dumps({{k: os.environ.get(k) for k in "
        "('BASIC_MEMORY_MCP_PROJECT', 'BASIC_MEMORY_CONFIG_DIR')}))\n"
    )
    probe.chmod(0o755)
    spec = {
        "argv": [str(probe), "mcp"],
        "env": {"BASIC_MEMORY_MCP_PROJECT": "memory", "BASIC_MEMORY_CONFIG_DIR": "/c"},
    }
    env = dict(bare, MEMLANE_BIN=_fake_memlane(tmp_path, spec))
    done = _run(["mcp"], env, "")
    assert json.loads(done.stdout) == {"BASIC_MEMORY_MCP_PROJECT": "memory", "BASIC_MEMORY_CONFIG_DIR": "/c"}


def test_plugin_files_point_at_the_launcher() -> None:
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())
    command = hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "bin/memlane-run" in command and "brief --hook" in command
    mcp = json.loads((ROOT / ".mcp.json").read_text())
    server = next(iter(mcp["mcpServers"].values()))
    assert server["env"]["BASIC_MEMORY_MCP_PROJECT"] == "memory"
    assert any("memlane-run" in a for a in server["args"])


def test_versions_agree() -> None:
    import re

    from memlane import __version__

    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    pyproject = (ROOT / "pyproject.toml").read_text()
    match = re.search(r'^version = "([^"]+)"', pyproject, re.M)
    assert plugin["version"] == __version__
    assert match is None or match.group(1) == __version__
