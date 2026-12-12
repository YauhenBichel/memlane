"""`mcp-config` and `brief --format`: other clients get a printed entry and a briefing, nothing edited."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from memlane import brief, cli, clients
from memlane.config import Config

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib

CMD = "/opt/tools/bin/memlane"


def _tree(root: Path) -> dict[str, tuple[int, float]]:
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime)
        for p in root.rglob("*")
        if p.is_file()
    }


def _parse(client: str, text: str) -> dict[str, object]:
    if clients.CLIENTS[client].fmt == "json":
        server = json.loads(text)["mcpServers"][clients.SERVER_NAME]
    else:
        server = tomllib.loads(text)["mcp_servers"][clients.SERVER_NAME]
    assert isinstance(server, dict)
    return server


@pytest.mark.parametrize("client", sorted(clients.CLIENTS))
def test_entry_serves_the_cloud_project_only(client: str, env: dict[str, str]) -> None:
    text = clients.render(clients.CLIENTS[client], clients.entry(CMD, env))
    server = _parse(client, text)
    assert server["command"] == CMD
    assert server["args"] == ["mcp", "--project", "memory"]
    assert isinstance(server["env"], dict)
    assert server["env"]["BASIC_MEMORY_MCP_PROJECT"] == "memory"
    assert "memory-local" not in text


def test_codex_table_has_a_startup_timeout(env: dict[str, str]) -> None:
    server = _parse("codex", clients.render(clients.CLIENTS["codex"], clients.entry(CMD, env)))
    assert server["startup_timeout_sec"] == clients.CODEX_STARTUP_TIMEOUT_S


def test_only_memlane_folder_variables_are_passed(env: dict[str, str]) -> None:
    fake = dict(env, MEMLANE_HOME="/srv/alice/facts", API_TOKEN="not-a-real-value", EDITOR="vi")
    passed = clients.entry(CMD, fake)["env"]
    assert passed == {
        "XDG_CONFIG_HOME": env["XDG_CONFIG_HOME"],
        "XDG_STATE_HOME": env["XDG_STATE_HOME"],
        "XDG_CACHE_HOME": env["XDG_CACHE_HOME"],
        "MEMLANE_HOME": "/srv/alice/facts",
        "BASIC_MEMORY_MCP_PROJECT": "memory",
    }


def test_unset_and_empty_variables_are_left_out() -> None:
    assert clients.entry(CMD, {"XDG_STATE_HOME": "", "PATH": "/usr/bin"})["env"] == {
        "BASIC_MEMORY_MCP_PROJECT": "memory"
    }


@pytest.mark.parametrize("client", sorted(clients.CLIENTS))
def test_odd_paths_survive_quoting(client: str) -> None:
    odd = '/Users/you/My Tools/"quoted"\\memlane'
    env = {"MEMLANE_HOME": "/Users/you/facts ünïcode"}
    server = _parse(client, clients.render(clients.CLIENTS[client], clients.entry(odd, env)))
    assert server["command"] == odd
    assert isinstance(server["env"], dict)
    assert server["env"]["MEMLANE_HOME"] == "/Users/you/facts ünïcode"


def test_command_is_found_on_path(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "memlane"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    assert clients.memlane_command({"PATH": str(bindir)}, argv0="") == str(exe)


def test_command_falls_back_to_the_running_script_then_the_bare_name(tmp_path: Path) -> None:
    script = tmp_path / "venv" / "memlane"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    assert clients.memlane_command({"PATH": str(tmp_path / "none")}, argv0=str(script)) == str(script)
    assert clients.memlane_command({"PATH": str(tmp_path / "none")}, argv0="/x/pytest") == "memlane"


@pytest.mark.parametrize("client", sorted(clients.CLIENTS))
def test_cli_prints_and_writes_nothing(
    client: str, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    home = Path(env["HOME"])
    for name in (".cursor/mcp.json", ".codex/config.toml"):
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n" if name.endswith(".json") else "# mine\n", encoding="utf-8")
    before = _tree(home)
    assert cli.main(["mcp-config", client, "--command", CMD]) == 0
    out = capsys.readouterr()
    assert _parse(client, out.out)["command"] == CMD
    assert clients.CLIENTS[client].label in out.err
    assert "Basic Memory is not installed" in out.err  # the fake user has no `bm`
    assert _tree(home) == before


def test_cli_hints_when_memlane_is_not_on_path(env: dict[str, str], monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PATH", env["HOME"])  # no memlane there
    monkeypatch.setattr(sys, "argv", ["/x/pytest"])
    assert cli.main(["mcp-config", "cursor"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["mcpServers"]["basic-memory"]["command"] == "memlane"
    assert "full path" in out.err


def test_cli_reports_a_broken_config_but_still_prints(env: dict[str, str], capsys) -> None:  # type: ignore[no-untyped-def]
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True)
    (cdir / "config.toml").write_text("not = = toml", encoding="utf-8")
    assert cli.main(["mcp-config", "codex", "--command", CMD]) == 0
    out = capsys.readouterr()
    assert _parse("codex", out.out)["command"] == CMD
    assert "memlane doctor" in out.err


def test_unknown_client_is_refused(env: dict[str, str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["mcp-config", "vscode"])
    assert exc.value.code == 2


# --- brief --format ----------------------------------------------------------------------------


def _repo(tmp_path: Path, name: str = "shop") -> Path:
    repo = tmp_path / "work" / name
    (repo / ".git").mkdir(parents=True)
    return repo


def _store(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "style", "Answer briefly.", title="Style", sensitivity="cloud")
    write_note(
        cfg.cloud_project / "projects" / "shop",
        "db",
        "The shop uses SQLite in tests.",
        title="Test DB",
        sensitivity="cloud",
        pin=True,
    )
    write_note(
        cfg.cloud_project / "global", "secret-ish", "LOCALMARK private.", title="L", sensitivity="local"
    )
    write_note(cfg.local_project / "global", "far", "LOCALMARK2 private.", sensitivity="cloud")


def test_brief_json(cfg: Config, tmp_path: Path, write_note, capsys) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    repo = _repo(tmp_path)
    assert cli.main(["brief", "--cwd", str(repo), "--format", "json"]) == 0
    out = capsys.readouterr()
    data = json.loads(out.out)
    assert data["schema"] == brief.JSON_SCHEMA
    assert data["scope"] == "project:shop"
    assert data["chars"] == len(data["context"]) > 0
    assert data["context"].startswith(brief.PREAMBLE[:20])
    assert {f["title"] for f in data["facts"]} == {"Style", "Test DB"}
    shop = next(f for f in data["facts"] if f["title"] == "Test DB")
    assert shop == {
        "title": "Test DB",
        "type": "fact",
        "scope": "project:shop",
        "pin": True,
        "text": "The shop uses SQLite in tests.",
    }
    assert "LOCALMARK" not in out.out
    assert data["status"] in out.err


def test_brief_text_is_the_default_and_matches_json_context(
    cfg: Config, tmp_path: Path, write_note, capsys
) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    repo = str(_repo(tmp_path))
    cli.main(["brief", "--cwd", repo])
    plain = capsys.readouterr().out
    cli.main(["brief", "--cwd", repo, "--format", "text"])
    text = capsys.readouterr().out
    cli.main(["brief", "--cwd", repo, "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert plain == text == data["context"] + "\n"


def test_brief_json_without_a_store(env: dict[str, str], tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.main(["brief", "--cwd", str(tmp_path), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["context"] == "" and data["facts"] == []
    assert "memlane init" in data["status"]


def test_brief_format_and_hook_do_not_mix(env: dict[str, str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["brief", "--hook", "--format", "json"])
    assert exc.value.code == 2
