"""init, doctor and the Basic Memory launcher, with a fake `bm` (no real Basic Memory, no network)."""

from __future__ import annotations

import json
import sqlite3
import stat
from collections.abc import Mapping
from pathlib import Path

import pytest

from memlane import bm, cli, config, doctor, init
from memlane.config import Config


class FakeBm:
    """Records calls; `project add` writes config.json the way Basic Memory 1.1 does."""

    def __init__(self, add_main: bool = True, fail: str = "") -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.add_main = add_main
        self.fail = fail

    def __call__(self, argv: list[str], env: Mapping[str, str]) -> bm.Result:
        self.calls.append((list(argv), dict(env)))
        if argv[0] == "git":
            Path(argv[-1], ".git", "hooks").mkdir(parents=True, exist_ok=True)
            return bm.Result(0, "")
        if self.fail and self.fail in " ".join(argv):
            return bm.Result(1, "boom")
        if argv[1:3] == ["project", "add"]:
            folder = Path(env["BASIC_MEMORY_CONFIG_DIR"])
            cfg_file = folder / "config.json"
            data = json.loads(cfg_file.read_text()) if cfg_file.exists() else {"projects": {}}
            if self.add_main:
                data["projects"]["main"] = str(Path(env["BASIC_MEMORY_HOME"]) / "main")
            data["projects"][argv[3]] = argv[4]
            cfg_file.write_text(json.dumps(data))
        return bm.Result(0, "")

    def argvs(self, project: str | None = None) -> list[list[str]]:
        return [
            a[1:]
            for a, e in self.calls
            if a[0] != "git" and (project is None or e.get("BASIC_MEMORY_MCP_PROJECT") == project)
        ]


@pytest.fixture
def fake_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    exe = tmp_path / "bin" / "bm"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setenv("MEMLANE_BM", str(exe))
    return str(exe.resolve())


def _init(cfg: Config, runner: FakeBm, **kw: object) -> int:
    return init.run(cfg, yes=True, ask=lambda _q: True, runner=runner, **kw)  # type: ignore[arg-type]


# --- init ----------------------------------------------------------------------------------------


def test_init_creates_a_private_store(env: dict[str, str]) -> None:
    cfg = config.load(env)
    runner = FakeBm()
    assert _init(cfg, runner) == 0
    for project in (cfg.cloud_project, cfg.local_project):
        for name in ("global", "projects", "history"):
            assert stat.S_IMODE((project / name).stat().st_mode) == 0o700
        hook = project / ".git" / "hooks" / "pre-commit"
        assert hook.is_file() and hook.stat().st_mode & 0o111
        assert "memlane" in hook.read_text()
    assert stat.S_IMODE(cfg.config_file.stat().st_mode) == 0o600
    assert config.load(env).store == cfg.store
    assert runner.argvs() == []  # no Basic Memory without --with


def test_init_keeps_an_existing_config(env: dict[str, str]) -> None:
    cfg = config.load(env)
    cfg.config_file.parent.mkdir(parents=True)
    cfg.config_file.write_text("# mine\n")
    _init(cfg, FakeBm())
    assert cfg.config_file.read_text() == "# mine\n"


def test_init_with_basic_memory(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    runner = FakeBm()
    assert _init(cfg, runner, with_bm=True) == 0
    for project, folder in (("memory", cfg.cloud_project), ("memory-local", cfg.local_project)):
        steps = runner.argvs(project)
        assert ["project", "add", project, str(folder)] in steps
        assert ["config", "set", "default_search_type", "text"] in steps
        assert ["config", "set", "auto_update", "false"] in steps
        envs = [e for a, e in runner.calls if e.get("BASIC_MEMORY_MCP_PROJECT") == project]
        assert {e["BASIC_MEMORY_CONFIG_DIR"] for e in envs} == {str(bm.config_dir_for(cfg, project))}
        assert {e["BASIC_MEMORY_HOME"] for e in envs} == {str(bm.home_dir(cfg))}
    assert bm.check_config_dir(cfg, "memory") is None
    assert bm.check_config_dir(cfg, "memory-local") is None
    assert not (Path(env["HOME"]) / "basic-memory").exists()
    assert not (Path(env["HOME"]) / ".basic-memory").exists()


def test_init_hybrid_is_opt_in(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    runner = FakeBm()
    _init(cfg, runner, with_bm=True, hybrid_search=True)
    assert ["config", "set", "default_search_type", "hybrid"] in runner.argvs("memory")
    loaded = config.load(env)
    assert loaded.bm_search == "hybrid"
    assert bm.env_for(loaded, "memory", {})["FASTEMBED_CACHE_PATH"].startswith(env["XDG_CACHE_HOME"])
    assert "FASTEMBED_CACHE_PATH" not in bm.env_for(cfg, "memory", {})


def test_init_stops_on_a_failed_step(env: dict[str, str], fake_exe: str) -> None:
    assert _init(config.load(env), FakeBm(fail="auto_update"), with_bm=True) == 1


def test_init_declined_install(env: dict[str, str]) -> None:
    cfg = config.load(env)
    runner = FakeBm()
    assert init.run(cfg, with_bm=True, ask=lambda _q: False, runner=runner) == 0
    assert runner.argvs() == []


# --- the locked MCP server ---------------------------------------------------------------------


def _set_up(cfg: Config, fake_exe: str) -> None:
    assert _init(cfg, FakeBm(), with_bm=True) == 0


def test_mcp_without_bm_is_quiet(cfg: Config) -> None:
    spec = bm.mcp_spec(cfg)
    assert spec["argv"] is None and spec["fatal"] is False
    assert "not installed" in spec["reason"]


def test_mcp_not_set_up_is_quiet(cfg: Config, fake_exe: str) -> None:
    spec = bm.mcp_spec(cfg)
    assert spec["argv"] is None and spec["fatal"] is False


def test_mcp_spec_locks_the_project(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    spec = bm.mcp_spec(cfg)
    assert spec["argv"] == [fake_exe, "mcp"]
    assert spec["env"]["BASIC_MEMORY_MCP_PROJECT"] == "memory"
    assert spec["env"]["BASIC_MEMORY_CONFIG_DIR"] == str(bm.cloud_dir(cfg))
    local = bm.mcp_spec(cfg, "memory-local")
    assert local["env"]["BASIC_MEMORY_CONFIG_DIR"] == str(bm.local_dir(cfg))


def _edit(cfg: Config, project: str, change) -> None:  # type: ignore[no-untyped-def]
    path = bm.config_dir_for(cfg, project) / "config.json"
    data = json.loads(path.read_text())
    change(data["projects"])
    path.write_text(json.dumps(data))


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.__setitem__("memory-local", "/anywhere"),
        lambda p: p.__setitem__("main", "/somewhere/else"),
        lambda p: p.__setitem__("memory", "/not/the/store"),
        lambda p: p.pop("memory"),
        lambda p: p.__setitem__("extra", {"path": "/x"}),
    ],
)
def test_mcp_fails_closed(env: dict[str, str], fake_exe: str, change) -> None:  # type: ignore[no-untyped-def]
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    _edit(cfg, "memory", change)
    spec = bm.mcp_spec(cfg)
    assert spec["argv"] is None and spec["fatal"] is True


def test_mcp_fails_closed_on_missing_or_broken_config(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    path = bm.cloud_dir(cfg) / "config.json"
    path.write_text("{not json")
    assert bm.mcp_spec(cfg)["fatal"] is True
    path.unlink()
    assert bm.mcp_spec(cfg)["fatal"] is True


def test_mcp_accepts_dict_project_entries(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    _edit(cfg, "memory", lambda p: p.__setitem__("memory", {"path": str(cfg.cloud_project)}))
    assert bm.mcp_spec(cfg)["argv"]


def test_print_cmd_exit_codes(env: dict[str, str], fake_exe: str, capsys) -> None:  # type: ignore[no-untyped-def]
    cfg = config.load(env)
    assert cli.main(["mcp", "--print-cmd"]) == 0  # not set up: quiet
    _set_up(cfg, fake_exe)
    capsys.readouterr()
    assert cli.main(["mcp", "--print-cmd", "--project", "memory-local"]) == 0
    assert json.loads(capsys.readouterr().out)["env"]["BASIC_MEMORY_MCP_PROJECT"] == "memory-local"
    _edit(cfg, "memory", lambda p: p.__setitem__("memory-local", str(cfg.local_project)))
    assert cli.main(["mcp", "--print-cmd"]) == 1


def test_reindex(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    runner = FakeBm()
    assert bm.reindex(cfg, ["memory", "memory-local"], runner=runner) == 0
    assert runner.argvs("memory") == [["project", "index", "memory"]]
    assert runner.argvs("memory-local") == [["project", "index", "memory-local"]]
    rebuild = FakeBm()
    bm.reindex(cfg, ["memory"], rebuild=True, runner=rebuild)
    assert rebuild.argvs() == [["reindex"]]


def test_find_bm(cfg: Config, fake_exe: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert bm.find_bm(cfg) == fake_exe
    monkeypatch.delenv("MEMLANE_BM")
    assert bm.find_bm(cfg, {"PATH": str(Path(fake_exe).parent), "HOME": str(tmp_path)}) == fake_exe
    assert bm.find_bm(cfg, {"PATH": "", "HOME": str(tmp_path)}) is None


def test_supported_versions() -> None:
    assert bm.supported("basic-memory v1.1.0")
    assert bm.supported("1.1.7")
    assert not bm.supported("1.2.0")
    assert not bm.supported("")


# --- doctor --------------------------------------------------------------------------------------


def _doctor(cfg: Config, **kw: object) -> tuple[int, str]:
    lines: list[str] = []
    code = doctor.run(cfg, out=lines.append, **kw)  # type: ignore[arg-type]
    return code, "\n".join(lines)


def test_doctor_counts_and_flags(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "A fact.", sensitivity="cloud")
    code, out = _doctor(cfg)
    assert code == 0
    write_note(cfg.local_project / "global", "leak", "Should not be here.", sensitivity="cloud")
    code, out = _doctor(cfg)
    assert code == 1
    assert "Should not be here" not in out  # never a note's text


def test_doctor_checks_bm_folders(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    code, out = _doctor(cfg)
    assert code == 0, out
    _edit(cfg, "memory", lambda p: p.__setitem__("memory-local", str(cfg.local_project)))
    code, out = _doctor(cfg)
    assert code == 1 and "memory-local" in out


def test_doctor_reads_the_database_canary(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    con = sqlite3.connect(bm.cloud_dir(cfg) / "memory.db")
    con.execute("CREATE TABLE project (name TEXT)")
    con.executemany("INSERT INTO project VALUES (?)", [("memory",), ("main",)])
    con.commit()
    assert _doctor(cfg)[0] == 0
    con.execute("INSERT INTO project VALUES ('memory-local')")
    con.commit()
    con.close()
    code, out = _doctor(cfg)
    assert code == 1 and "reindex --rebuild" in out


def test_doctor_warns_about_home_folders(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)
    (Path(env["HOME"]) / ".basic-memory").mkdir()
    code, out = _doctor(cfg)
    assert code == 0 and ".basic-memory" in out


def test_doctor_bm_calls(env: dict[str, str], fake_exe: str) -> None:
    cfg = config.load(env)
    _set_up(cfg, fake_exe)

    def runner(argv: list[str], env_: Mapping[str, str]) -> bm.Result:
        if argv[1:] == ["--version"]:
            return bm.Result(0, "basic-memory 1.1.0\n")
        return bm.Result(0, '{"pending": 2}')

    code, out = _doctor(cfg, call_bm=True, runner=runner)
    assert code == 0
    assert "version" in out and "reindex --project memory" in out
