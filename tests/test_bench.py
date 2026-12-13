"""`memlane bench`: the synthetic store, the isolated environment, and that it never touches yours."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from memlane import bench, cli, frontmatter


def _tree(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """Every file under root: (size, mtime_ns, content)."""
    out = {}
    for dirpath, _, files in os.walk(root):
        for name in files:
            path = Path(dirpath) / name
            st = path.stat()
            out[str(path.relative_to(root))] = (st.st_size, st.st_mtime_ns, path.read_bytes())
    return out


@pytest.fixture
def real_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for the user's own home: config, state and store with a fact, all in os.environ."""
    home = tmp_path / "real-home"
    store_root = home / "memlane"
    fact = store_root / "memory" / "global" / "mine.md"
    fact.parent.mkdir(parents=True)
    fact.write_text("---\ntitle: Mine\nscope: global\nsensitivity: cloud\n---\nMy own fact.\n")
    config_dir = home / ".config" / "memlane"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(f'store = "{store_root}"\n')
    state_dir = home / ".local" / "state" / "memlane"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text("{}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("MEMLANE_HOME", str(store_root))
    monkeypatch.setenv("MEMLANE_LLM_HARNESS_RULES", str(home / "rules.json"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.delenv("MEMLANE_METRICS", raising=False)  # metrics on: they must land in the temp state
    return home


def test_store_shape(tmp_path: Path) -> None:
    stored = bench.make_store(tmp_path / "store", bench.Shape())
    assert stored["facts"] == 167 and stored["scopes"] == 5
    assert 1300 <= stored["avg_chars"] <= 1700
    assert 2700 <= stored["max_line_chars"] <= 3000
    notes = sorted((tmp_path / "store").rglob("*.md"))
    assert len(notes) == 167
    scopes = set()
    for path in notes:
        meta, body = frontmatter.parse(path.read_text(encoding="utf-8"))
        assert "\n" not in body.strip()  # one long line, like a real fact
        scopes.add(meta["scope"])
    assert scopes == {"global", *(f"project:demo-{i}" for i in range(4))}


def test_env_drops_everything_that_points_elsewhere(tmp_path: Path) -> None:
    parent = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/Users/you",
        "XDG_CONFIG_HOME": "/Users/you/.config",
        "XDG_DATA_HOME": "/Users/you/.local/share",
        "MEMLANE_HOME": "/Users/you/memlane",
        "MEMLANE_LLM_HARNESS_RULES": "/Users/you/rules.json",
        "HARNESS_MEMORY_TIER_CHARS": "10",
        "LLM_HOPS_TOKEN": "x",
        "CLAUDE_CONFIG_DIR": "/Users/you/.claude",
        "BASIC_MEMORY_HOME": "/Users/you/bm",
        "SOMETHING_ELSE": "y",
    }
    env = bench.bench_env(tmp_path, parent)
    assert env["PATH"] == "/usr/bin:/bin"
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "MEMLANE_HOME"):
        assert Path(env[key]).is_relative_to(tmp_path), key
    for key in parent:
        if key not in ("PATH", "HOME", "XDG_CONFIG_HOME", "MEMLANE_HOME"):
            assert key not in env, key
    assert "/Users/you" not in json.dumps(env)


def test_bench_never_touches_the_real_store(real_user: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _tree(real_user)
    seen: list[dict[str, str]] = []
    temps: list[Path] = []
    run_step = bench._run
    run_once = bench.run_once

    def spy_run(args: list[str], env: dict[str, str], cwd: Path) -> float:
        seen.append(env)
        return run_step(args, env, cwd)

    def spy_once(tmp: Path, shape: bench.Shape) -> tuple[dict[str, float], dict[str, int]]:
        temps.append(tmp)
        return run_once(tmp, shape)

    monkeypatch.setattr(bench, "_run", spy_run)
    monkeypatch.setattr(bench, "run_once", spy_once)
    report = bench.run(bench.Shape(facts=12, projects=2), repeat=1)

    assert _tree(real_user) == before  # nothing read-modified, nothing added
    assert len(seen) == len(bench.STEPS)
    for env in seen:
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "MEMLANE_HOME"):
            assert not Path(env[key]).is_relative_to(real_user), key
            assert Path(env[key]).is_relative_to(temps[0]), key
        assert "MEMLANE_LLM_HARNESS_RULES" not in env and "CLAUDE_CONFIG_DIR" not in env
    assert not temps[0].exists()  # the throwaway folder is gone
    assert [s.name for s in report.steps] == list(bench.STEPS)
    assert all(s.runs and s.runs[0] > 0 for s in report.steps)


def test_cli_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["bench", "--facts", "6", "--repeat", "1", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "memlane-bench/1"
    assert data["store"]["facts"] == 6
    assert [s["step"] for s in data["steps"]] == list(bench.STEPS)
    assert all(s["median_s"] > 0 and len(s["runs_s"]) == 1 for s in data["steps"])


def test_render() -> None:
    report = bench.Report(
        shape=bench.Shape(),
        stored={"facts": 167, "scopes": 5, "avg_chars": 1500, "max_line_chars": 2990},
        steps=[bench.Step(name, [0.2, 0.1, 0.3]) for name in bench.STEPS],
        repeat=3,
    )
    text = bench.render(report)
    assert "167 facts" in text and "3 run(s)" in text
    assert "refresh, cold" in text and "0.200" in text and "0.100" in text


def test_bad_arguments_and_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["bench", "--repeat", "0"]) == 2

    def broken(args: list[str], env: dict[str, str], cwd: Path) -> float:
        raise RuntimeError("`memlane recall --refresh` exited 1: boom")

    monkeypatch.setattr(bench, "_run", broken)
    assert cli.main(["bench", "--facts", "3", "--repeat", "1"]) == 1
    assert "exited 1" in capsys.readouterr().err
