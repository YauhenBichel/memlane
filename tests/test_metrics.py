"""metrics.jsonl: counts only, private, rotated, switchable, and never in the way of a command."""

from __future__ import annotations

import io
import json
import os
import stat
import time
from pathlib import Path

import pytest

from memlane import cli, config, doctor, metrics, recall
from memlane.config import Config

CANARY = "zqxcanary"  # every made-up title, text, path and session id below carries it


def _lines(cfg: Config) -> list[dict]:  # type: ignore[type-arg]
    path = cfg.metrics_file
    return (
        [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    )


def _run(argv: list[str], monkeypatch: pytest.MonkeyPatch, stdin: str = "") -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return cli.main(argv)


@pytest.fixture
def canary_store(cfg: Config, tmp_path: Path, write_note, env: dict[str, str]) -> Path:  # type: ignore[no-untyped-def]
    """A store whose every note title, body and folder carries the canary; a repo folder mapped to a slug."""
    repo = tmp_path / f"{CANARY}-real-folder" / "work"
    (repo / ".git").mkdir(parents=True)
    scopes_toml = Path(env["XDG_CONFIG_HOME"]) / "memlane" / "scopes.toml"
    scopes_toml.parent.mkdir(parents=True, exist_ok=True)
    scopes_toml.write_text(f'[roots]\n"{repo}" = "shop"\n', encoding="utf-8")
    write_note(
        cfg.cloud_project / "global",
        f"{CANARY}-g",
        f"The {CANARY} global fact.",
        title=f"{CANARY} g",
        sensitivity="cloud",
    )
    write_note(
        cfg.cloud_project / "projects" / "shop",
        f"{CANARY}-p",
        f"The {CANARY} shop fact.",
        title=f"{CANARY} p",
        sensitivity="cloud",
        scope="project:shop",
    )
    write_note(
        cfg.local_project / "global",
        f"{CANARY}-l",
        f"A local {CANARY} fact that stays on this machine, long enough to fingerprint.",
        title=f"{CANARY} l",
        sensitivity="local",
    )
    secret = "API_" + "KEY=" + "abcdefghijklmnop" + "qrstuvwx"  # made up, built at run time
    write_note(
        cfg.cloud_project / "global",
        f"{CANARY}-s",
        f"{CANARY} {secret}",
        title=f"{CANARY} s",
        sensitivity="cloud",
    )
    (cfg.cloud_project / "inbox").mkdir(exist_ok=True)
    write_note(cfg.cloud_project / "inbox", f"{CANARY}-inbox", f"{CANARY} waits.", title=f"{CANARY} i")
    return repo


def test_no_text_title_or_path_reaches_metrics(  # type: ignore[no-untyped-def]
    cfg: Config, canary_store: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(canary_store)
    hook = json.dumps({"session_id": f"{CANARY}-session", "cwd": str(canary_store), "source": "startup"})
    projects = tmp_path / "claude-projects" / f"-{CANARY}-work" / "memory"
    projects.mkdir(parents=True)
    (projects / f"{CANARY}.md").write_text(
        f"---\nname: {CANARY}\ntype: project\n---\n{CANARY} fact\n", encoding="utf-8"
    )
    runs = [
        (["brief", "--cwd", str(canary_store)], ""),
        (["brief", "--hook"], hook),
        (["recall", "--refresh"], ""),
        (["observe", "--mark", "--hook"], hook),
        (["observe", "--pending"], ""),
        (["review", "propose", "--no-model"], ""),
        (["review", "propose"], ""),
        (["review", "show"], ""),
        (["doctor"], ""),
        (
            [
                "migrate",
                "--plan",
                "--source",
                str(projects.parent.parent),
                "--out",
                str(tmp_path / f"{CANARY}-plan"),
            ],
            "",
        ),
    ]
    for argv, stdin in runs:
        _run(argv, monkeypatch, stdin)
    capsys.readouterr()
    text = cfg.metrics_file.read_text(encoding="utf-8")
    rows = _lines(cfg)
    assert [r["cmd"] for r in rows] == [
        "brief",
        "brief",
        "recall.refresh",
        "observe.mark",
        "observe.pending",
        "review.propose",
        "review.propose",
        "review.show",
        "doctor",
        "migrate.plan",
    ]
    assert CANARY not in text
    assert str(tmp_path) not in text and str(Path.home()) not in text
    assert "/" not in text.replace('"memlane":', "")  # no path of any kind
    assert "abcdefghijklmnop" not in text
    for row in rows:
        assert set(row) <= {
            "v",
            "ts",
            "memlane",
            "cmd",
            "ms",
            "exit",
            "status",
            "hook",
            "n",
            "refresh",
            "scopes",
        }
        for key in ("n", "refresh"):
            assert all(isinstance(v, (int, float)) for v in row.get(key, {}).values())
        for name, values in row.get("scopes", {}).items():
            assert recall.valid_name(name)
            assert all(isinstance(v, (int, float)) for v in values.values())
    by_cmd = {r["cmd"]: r for r in rows}
    assert rows[0]["n"]["quarantined_now"] == 1  # the first briefing moved the made-up key away
    assert by_cmd["recall.refresh"]["n"]["quarantined"] == 1
    assert by_cmd["recall.refresh"]["n"]["inbox"] == 1
    assert "shop" in by_cmd["recall.refresh"]["scopes"]
    assert by_cmd["doctor"]["scopes"]["global"]["store_notes"] >= 2
    assert by_cmd["brief"]["scopes"]["shop"]["brief_facts"] >= 1
    assert rows[1].get("hook") is True


def test_file_and_folder_are_private(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    os.umask(0o022)
    _run(["doctor"], monkeypatch)
    assert stat.S_IMODE(cfg.metrics_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.metrics_file.parent.stat().st_mode) == 0o700
    cfg.metrics_file.chmod(0o644)
    _run(["doctor"], monkeypatch)
    assert stat.S_IMODE(cfg.metrics_file.stat().st_mode) == 0o600


def test_rotation_keeps_one_generation(tmp_path: Path) -> None:
    path = tmp_path / "state" / "metrics.jsonl"
    record = {"v": 1, "cmd": "brief", "pad": "x" * 500}
    for _ in range(50):
        assert metrics.write(path, record, max_bytes=10_000)
    assert path.stat().st_size <= 10_000
    assert metrics.rotated(path).exists()
    assert metrics.rotated(path).stat().st_size <= 10_000
    assert not path.with_name("metrics.jsonl.2").exists()


def test_switched_off_by_config_and_env(
    env: dict[str, str], cfg: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMLANE_METRICS", "off")
    _run(["doctor"], monkeypatch)
    assert not cfg.metrics_file.exists()
    monkeypatch.delenv("MEMLANE_METRICS")
    cfg.config_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.config_file.write_text("[metrics]\nenabled = false\n", encoding="utf-8")
    _run(["doctor"], monkeypatch)
    assert not cfg.metrics_file.exists()


def test_symlink_is_refused(cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "elsewhere.txt"
    target.write_text("", encoding="utf-8")
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.metrics_file.symlink_to(target)
    assert _run(["doctor"], monkeypatch) == 0
    assert target.read_text(encoding="utf-8") == ""
    assert "symlink" in (metrics.problem(cfg) or "")


def test_a_failed_write_never_fails_the_command(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object, **_kw: object) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(metrics.os, "write", boom)
    assert _run(["brief", "--cwd", str(cfg.store)], monkeypatch) == 0
    monkeypatch.setattr(metrics, "write", boom)
    assert _run(["recall", "--refresh"], monkeypatch) == 0
    capsys.readouterr()


def test_bad_config_writes_nothing(env: dict[str, str], cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg.config_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.config_file.write_text("[metrics]\nmax_bytes = 5\n", encoding="utf-8")
    assert _run(["doctor"], monkeypatch) == 2
    assert not cfg.metrics_file.exists()


def test_exception_is_recorded_and_raised(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kw: object) -> int:
        raise RuntimeError("x")

    monkeypatch.setattr(doctor, "run", boom)
    with pytest.raises(RuntimeError):
        _run(["doctor"], monkeypatch)
    assert _lines(cfg)[-1]["status"] == "exception"


def test_unrecorded_commands(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (["paths"], ["recall"], ["stats"], ["scan", "--all"]):
        _run(argv, monkeypatch)
    capsys.readouterr()
    assert not cfg.metrics_file.exists()


def test_sanitizers_drop_anything_but_names_and_numbers() -> None:
    run = metrics.Run("not-a-command")
    run.status = "Has /a path"
    run.counts = {"ok": 1, "Bad Key": 2, "text": "a fact", "flag": True, "nested": {"a": 1}, "x" * 60: 1}
    run.scopes = {"shop": {"ms": 3, "title": "a fact"}, "../etc": {"ms": 1}, "UPPER": {"ms": 1}}
    out = run.record(0)
    assert out["cmd"] == "other"
    assert out["status"] == "other"
    assert out["n"] == {"ok": 1, "flag": 1}
    assert out["scopes"] == {"shop": {"ms": 3}}


def test_config_validation(env: dict[str, str]) -> None:
    root = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    root.mkdir(parents=True)
    for bad in ('enabled = "yes"', "max_bytes = 1", "tier_chars = 0", "hops_url = 3"):
        (root / "config.toml").write_text(f"[metrics]\n{bad}\n", encoding="utf-8")
        with pytest.raises(config.ConfigError):
            config.load(env)
    (root / "config.toml").write_text("[metrics]\ntier_chars = 500\n", encoding="utf-8")
    assert config.load(env).metrics.tier_chars == 500
    assert config.load({**env, "HARNESS_MEMORY_TIER_CHARS": "800"}).metrics.tier_chars == 800
    assert config.load({**env, "HARNESS_MEMORY_TIER_CHARS": "junk"}).metrics.tier_chars == 500


def test_doctor_warns_when_missing_or_unwritable(cfg: Config) -> None:
    out: list[str] = []
    doctor.check_metrics(cfg, doctor.Report(out.append))
    assert any("warn" in line and "missing" in line for line in out)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.metrics_file.write_text("", encoding="utf-8")
    cfg.metrics_file.chmod(0o400)
    out.clear()
    r = doctor.Report(out.append)
    doctor.check_metrics(cfg, r)
    if os.geteuid() != 0:
        assert r.warnings == 1 and any("not writable" in line for line in out)
    cfg.metrics_file.chmod(0o600)
    out.clear()
    doctor.check_metrics(cfg, doctor.Report(out.append))
    assert any(line.startswith("  ok") for line in out)


# --- the per-tier cut, as llm-harness makes it ---------------------------------------------------


def test_cut_to_budget_matches_llm_harness() -> None:
    # llm-harness cutToBudget (src/recall.ts): whole facts while used + length <= chars, and a break at
    # the first that does not fit, so a short fact after it is cut too.
    assert recall.cut_to_budget(["a" * 10, "b" * 10, "c"], 20) == (2, 1)
    assert recall.cut_to_budget(["a" * 10, "b" * 10, "c"], 21) == (3, 0)
    assert recall.cut_to_budget(["a" * 15, "b" * 10, "c"], 20) == (1, 2)
    assert recall.cut_to_budget([], 100) == (0, 0)
    assert recall.cut_to_budget(["x" * 3000], 2000) == (0, 1)


def test_harness_len_counts_utf16_units() -> None:
    assert recall.harness_len("abc") == 3
    assert recall.harness_len("é") == 1
    assert recall.harness_len("\U0001f600") == 2  # one emoji, two UTF-16 units, as JavaScript counts it


def test_tier_counts() -> None:
    data = {"tiers": {"cloud": [{"text": "x" * 1500}, {"text": "y" * 1500}], "local": []}}
    counts = recall.tier_counts(data, 2000)
    assert counts["cloud_facts"] == 2 and counts["cloud_cut"] == 1
    assert counts["local_facts"] == 0 and counts["local_cut"] == 0


def test_overhead_is_small(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    """Lenient on purpose (CI machines are slow); tools/bench_metrics.py measures the 5 ms budget."""
    for i in range(200):
        write_note(
            cfg.cloud_project / "global", f"n{i}", f"Made-up fact number {i}. " * 8, sensitivity="cloud"
        )
    recall.refresh(cfg)
    datas = [json.loads(p.read_text(encoding="utf-8")) for p in cfg.recall_dir.glob("*.json")]
    run = metrics.start("recall.refresh")
    start = time.perf_counter()
    for data in datas:
        recall.tier_counts(data, cfg.metrics.tier_chars)
    run.counts.update(metrics.gauges(cfg))
    assert metrics.finish(0, cfg)
    assert (time.perf_counter() - start) * 1000 < 50
    metrics.discard()
