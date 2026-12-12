"""Recall snapshots for llm-harness (design 8.1, P6): format, tiers, order, fingerprints, writes, doctor, CLI.

Every fact here is made up. The fixtures in tests/fixtures/recall/ are llm-harness's own (#40).
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from memlane import __version__, cli, config, doctor, migrate_apply, recall, review, scan
from memlane.config import Config, RecallConfig

FIXTURES = Path(__file__).parent / "fixtures" / "recall"
SECRET_LINE = "DB_" + "PASSWORD=" + "hunter2" + "correcthorse"  # built at run time; made up
LONG_LOCAL = "The staging database for the shop runs on a private host behind the office VPN."
NOW = 1_800_000_000.0


def _repo(tmp_path: Path, name: str = "shop") -> Path:
    repo = tmp_path / "work" / name
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    return repo


def _tier(data: dict[str, Any], tier: str) -> list[str]:
    return [f["id"] for f in data["tiers"][tier]]


def _read(cfg: Config, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((cfg.recall_dir / f"{name}.json").read_text(encoding="utf-8"))
    return data


# --- the contract ------------------------------------------------------------------------------


def test_the_packaged_vectors_pass() -> None:
    data = recall.vectors()
    assert data["algorithm"] == recall.ALGORITHM and data["words"] == recall.WORDS
    assert recall.check_vectors() == []
    for v in data["vectors"]:
        assert recall.words_of(v["text"]) == v["words"]
        assert recall.shingle_hashes(v["text"]) == v["hashes"]


def test_words_follow_the_fingerprint_rule() -> None:
    assert recall.words_of("Ｆｕｌｌ-width_snake case, 42!") == ["full", "width", "snake", "case", "42"]
    assert recall.shingle_hashes("seven words are not enough for one") == []
    assert len(recall.shingle_hashes("one two three four five six seven eight nine")) == 2


def test_the_harness_fixture_validates_and_its_fingerprints_are_its_local_shingles() -> None:
    data = json.loads((FIXTURES / "harness-global.json").read_text(encoding="utf-8"))
    assert recall.validate(data, "global") == []
    local = [f["text"] for f in data["tiers"]["local"]]
    assert data["fingerprints"]["hashes"] == recall.fingerprints(local)
    assert recall.validate(data, "shop") == ["scope does not match the file name"]


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in ("$id", "description", "examples")}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def test_the_packaged_schema_is_the_harness_schema() -> None:
    ours = json.loads(recall.schema_text())
    theirs = json.loads((FIXTURES / "harness-schema.json").read_text(encoding="utf-8"))
    assert _strip(ours) == _strip(theirs)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda d: d.update(schema=2), "schema is 2"),
        (lambda d: d.update(schema=True), "schema is True"),
        (lambda d: d["tiers"].pop("cloud"), "tiers.cloud is not a list"),
        (lambda d: d["tiers"]["local"].append({"id": "x", "text": "  "}), "has no text"),
        (lambda d: d["fingerprints"].update(words=5), "fingerprints missing"),
        (lambda d: d["fingerprints"]["hashes"].append("ABCDEF0123456789"), "16 lowercase hex"),
        (lambda d: d.update(generator=3), "generator is not a string"),
    ],
)
def test_validate_names_what_is_wrong(change: Any, error: str) -> None:
    data = json.loads((FIXTURES / "harness-global.json").read_text(encoding="utf-8"))
    change(data)
    assert any(error in e for e in recall.validate(data, "global"))


# --- tiers and order ---------------------------------------------------------------------------


def test_tiers(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    write_note(
        g, "reviewed", "Answer in short sentences.", title="Style", sensitivity="cloud", reviewed="2026-12-01"
    )
    write_note(g, "plain", "Use metric units.", title="Units", sensitivity="cloud")
    write_note(g, "local", LONG_LOCAL, title="Staging", sensitivity="local")
    write_note(g, "missing", "No sensitivity at all.", title="Missing")
    write_note(g, "odd", "Says clouds.", title="Odd", sensitivity="clouds")
    write_note(cfg.local_project / "global", "says-cloud", "Lives in memory-local.", sensitivity="cloud")
    write_note(g, "session", "A session note.", type="session", sensitivity="cloud")
    write_note(g, "empty", "", title="Empty", sensitivity="cloud")
    write_note(cfg.cloud_project / "inbox", "in", "Inbox fact.", sensitivity="cloud")
    write_note(cfg.cloud_project / "history" / "shop", "h", "History.", sensitivity="cloud")

    data = recall.build(cfg, "global", now=NOW).data
    assert recall.validate(data, "global") == []
    assert _tier(data, "cloud_reviewed") == ["memory/global/reviewed.md"]
    assert sorted(_tier(data, "cloud")) == ["memory/global/plain.md", "memory/global/reviewed.md"]
    assert sorted(_tier(data, "local")) == [
        "memory-local/global/says-cloud.md",
        "memory/global/local.md",
        "memory/global/missing.md",
        "memory/global/odd.md",
    ]
    assert set(_tier(data, "cloud_reviewed")) <= set(_tier(data, "cloud"))
    texts = [f["text"] for f in data["tiers"]["local"]]
    assert data["fingerprints"] == {
        "algorithm": "sha256-64",
        "words": 8,
        "hashes": recall.fingerprints(texts),
    }
    assert "Staging: " + LONG_LOCAL in texts
    assert data["generated_at"] == "2027-01-15T08:00:00Z"
    assert data["generator"] == f"memlane {__version__}"


def test_order_follows_the_briefing_and_projects_come_after_globals(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    p = cfg.cloud_project / "projects" / "shop"
    write_note(g, "fact-new", "New fact.", mtime=NOW, sensitivity="cloud")
    write_note(g, "fact-old", "Old fact.", mtime=NOW - 100, sensitivity="cloud")
    write_note(g, "rule", "A rule.", mtime=NOW - 200, sensitivity="cloud", type="rule")
    write_note(g, "pinned", "Pinned.", mtime=NOW - 300, sensitivity="cloud", pin=True)
    write_note(p, "p-old", "Shop old.", mtime=NOW - 100, sensitivity="cloud")
    write_note(p, "p-new", "Shop new.", mtime=NOW, sensitivity="cloud")
    write_note(p, "p-pin", "Shop pinned.", mtime=NOW - 500, sensitivity="cloud", pin=True)
    write_note(cfg.cloud_project / "projects" / "other", "o", "Other.", sensitivity="cloud")

    glob = recall.build(cfg, "global").data
    names = [Path(i).stem for i in _tier(glob, "cloud")]
    assert names[0] == "pinned"
    assert names.index("rule") < names.index("fact-new") < names.index("fact-old")
    assert not any(n.startswith("p-") or n == "o" for n in names)  # global.json: global facts only

    shop = recall.build(cfg, "shop").data
    assert [Path(i).stem for i in _tier(shop, "cloud")] == names + ["p-pin", "p-new", "p-old"]
    assert recall.validate(shop, "shop") == []


def test_a_disagreeing_scope_drops_cloud_facts_and_keeps_local_ones(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    p = cfg.cloud_project / "projects" / "shop"
    write_note(p, "right", "Right.", sensitivity="cloud", scope="project:shop")
    write_note(p, "wrong", "Wrong.", sensitivity="cloud", scope="project:other")
    write_note(p, "wrong-local", LONG_LOCAL, sensitivity="local", scope="project:other")
    built = recall.build(cfg, "shop")
    assert _tier(built.data, "cloud") == ["memory/projects/shop/right.md"]
    assert _tier(built.data, "local") == ["memory/projects/shop/wrong-local.md"]
    assert built.skipped == 1


def test_a_scan_hit_is_held_back_from_the_cloud_tiers(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    write_note(g, "leak", f"Config: {SECRET_LINE}", sensitivity="cloud", reviewed="2026-12-01")
    write_note(g, "fine", "Fine.", sensitivity="cloud")
    built = recall.build(cfg, "global", scan.Scanner(use_detect_secrets=False))
    assert _tier(built.data, "cloud") == ["memory/global/fine.md"]
    assert _tier(built.data, "cloud_reviewed") == []
    assert built.held_back == 1
    assert (g / "leak.md").exists()  # held back, not quarantined
    assert "memory/global/leak.md" in _tier(recall.build(cfg, "global").data, "cloud")


def test_store_names_and_bad_names(cfg: Config) -> None:
    (cfg.cloud_project / "projects" / "shop").mkdir(parents=True)
    (cfg.local_project / "projects" / "lab").mkdir(parents=True)
    (cfg.cloud_project / "projects" / "Bad Name").mkdir(parents=True)
    assert recall.store_names(cfg) == ["global", "lab", "shop"]
    for bad in ("../x", "Bad", ""):
        with pytest.raises(ValueError):
            recall.build(cfg, bad)


# --- writing -----------------------------------------------------------------------------------


def test_refresh_writes_private_files_atomically(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "projects" / "shop", "a", "Shop fact.", sensitivity="cloud")
    result = recall.refresh(cfg)
    assert result.status == "ok" and result.written == 2 and result.errors == 0
    folder = cfg.recall_dir
    assert folder == Path(os.environ["XDG_STATE_HOME"]) / "memlane" / "recall"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert sorted(p.name for p in folder.iterdir()) == ["global.json", "shop.json"]  # no temp files
    for path in folder.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert recall.check_file(path).problems == []
    assert not any("Shop fact" in line for line in result.lines)


def test_an_unchanged_refresh_does_not_rewrite(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "A fact.", sensitivity="cloud")
    recall.refresh(cfg, now=NOW)
    path = cfg.recall_dir / "global.json"
    before = path.read_bytes()
    again = recall.refresh(cfg, now=NOW + 60)
    assert again.unchanged == 1 and again.written == 0
    assert path.read_bytes() == before
    path.chmod(0o644)  # a loose mode is rewritten even when the content is the same
    assert recall.refresh(cfg, now=NOW + 120).written == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_oversized_snapshot_keeps_the_previous_file(cfg: Config, write_note, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "A fact.", sensitivity="cloud")
    recall.refresh(cfg)
    path = cfg.recall_dir / "global.json"
    before = path.read_bytes()
    write_note(cfg.cloud_project / "global", "b", "Another fact.", sensitivity="cloud")
    monkeypatch.setattr(recall, "MAX_BYTES", 100)
    result = recall.refresh(cfg)
    assert result.errors == 1 and "too big" in result.lines[0]
    assert path.read_bytes() == before
    assert len(list(cfg.recall_dir.iterdir())) == 1


def test_stale_snapshots_are_removed_only_when_memlane_wrote_them(cfg: Config) -> None:
    folder = cfg.recall_dir
    (cfg.cloud_project / "projects" / "shop").mkdir(parents=True)
    recall.refresh(cfg)
    (cfg.cloud_project / "projects" / "shop").rmdir()
    theirs = json.loads((FIXTURES / "harness-global.json").read_text(encoding="utf-8"))
    theirs["scope"] = "hand"
    (folder / "hand.json").write_text(json.dumps(theirs), encoding="utf-8")
    (folder / "notes.txt").write_text("not a snapshot", encoding="utf-8")
    result = recall.refresh(cfg)
    assert result.removed == 1
    assert sorted(p.name for p in folder.iterdir()) == ["global.json", "hand.json", "notes.txt"]
    (cfg.cloud_project / "projects" / "lab").mkdir(parents=True)
    recall.refresh(cfg, names=["lab"])  # a scoped refresh removes nothing
    assert (folder / "hand.json").exists()


def test_snapshots_off_and_no_store(cfg: Config, env: dict[str, str]) -> None:
    off = dataclasses.replace(cfg, recall=RecallConfig(snapshots=False))
    assert recall.refresh(off).status == "off"
    assert not cfg.recall_dir.exists()
    bare = config.load({**env, "MEMLANE_HOME": str(Path(env["HOME"]) / "nowhere")})
    assert recall.refresh(bare).status == "no-store"


def test_config_reads_the_recall_table(env: dict[str, str], tmp_path: Path) -> None:
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True)
    (cdir / "config.toml").write_text(
        f'[recall]\nsnapshots = false\ndir = "{tmp_path / "snaps"}"\n', encoding="utf-8"
    )
    loaded = config.load(env)
    assert loaded.recall.snapshots is False and loaded.recall_dir == tmp_path / "snaps"
    (cdir / "config.toml").write_text('[recall]\nsnapshots = "yes"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(env)
    assert "[recall]" in config.render_default(config.load({**env, "XDG_CONFIG_HOME": str(tmp_path / "c")}))


# --- doctor ------------------------------------------------------------------------------------


def _doctor(cfg: Config) -> list[str]:
    lines: list[str] = []
    doctor.check_recall(cfg, doctor.Report(lines.append))
    return lines


def test_doctor_on_good_snapshots(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "secretish", LONG_LOCAL, sensitivity="local")
    write_note(cfg.local_project / "global", "short", "Tiny local.")
    recall.refresh(cfg)
    lines = _doctor(cfg)
    assert not any("FAIL" in line for line in lines)
    assert any("ok    global.json" in line for line in lines)
    assert any("1 local fact(s) under 8 words" in line for line in lines)
    assert not any("Tiny local" in line or "staging" in line for line in lines)
    assert recall.unguarded_local(cfg) == ["memory-local/global/short.md"]


def test_doctor_fails_on_what_llm_harness_refuses(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "local", LONG_LOCAL, sensitivity="local")
    (cfg.cloud_project / "projects" / "shop").mkdir(parents=True)
    (cfg.cloud_project / "projects" / "lab").mkdir(parents=True)
    recall.refresh(cfg)
    folder = cfg.recall_dir
    (folder / "shop.json").write_text("{not json", encoding="utf-8")
    (folder / "shop.json").chmod(0o600)
    (folder / "lab.json").chmod(0o666)
    data = _read(cfg, "global")
    data["fingerprints"]["hashes"] = data["fingerprints"]["hashes"][1:]
    (folder / "global.json").write_text(json.dumps(data), encoding="utf-8")
    lines = _doctor(cfg)
    fails = [line for line in lines if "FAIL" in line]
    assert any("shop.json: not JSON" in line for line in fails)
    assert any("lab.json: mode 666" in line for line in fails)
    assert any("global.json: 1 fingerprint(s)" in line for line in fails)


def test_doctor_warns_on_missing_and_extra(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    recall.refresh(cfg)
    (cfg.cloud_project / "projects" / "shop").mkdir(parents=True)
    data = _read(cfg, "global")
    data["fingerprints"]["hashes"] = ["0123456789abcdef"]
    path = cfg.recall_dir / "global.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o644)
    warns = [line for line in _doctor(cfg) if "warn" in line]
    assert any("no snapshot for scope shop" in line for line in warns)
    assert any("slow way" in line for line in warns)
    assert any("mode 644" in line for line in warns)


def test_doctor_counts_tier_characters(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    for i in range(30):
        write_note(cfg.cloud_project / "global", f"f{i}", "word " * 20, sensitivity="cloud")
    recall.refresh(cfg)
    assert any("llm-harness keeps the first 2,000" in line for line in _doctor(cfg))


def test_doctor_with_snapshots_off(cfg: Config) -> None:
    off = dataclasses.replace(cfg, recall=RecallConfig(snapshots=False))
    assert any("snapshots off" in line for line in _doctor(off))


def _review_fact(text: str) -> review.Fact:
    return review.Fact(
        rel="memory-local/global/x.md",
        path=Path("/nonexistent/x.md"),
        project="memory-local",
        scope="global",
        local=True,
        text=text,
        sha256="",
        meta={},
        mtime=NOW,
    )


def test_review_short_local_counts_fingerprint_words() -> None:
    assert review.SHORT_WORDS == recall.WORDS
    by_split = "port : 8080 - - - - -"  # eight by str.split, two by the fingerprint: not guarded
    by_words = "the-shop-api runs-on-port 8080-tcp"  # three by str.split, eight by the fingerprint: guarded
    short = {
        f.text
        for f in review.find_candidates([_review_fact(by_split), _review_fact(by_words)], NOW)
        if "short-local" in f.reasons
    }
    assert short == {by_split}
    assert recall.guarded(by_words) and not recall.guarded(by_split)


# --- the command line --------------------------------------------------------------------------


def test_cli_recall_refresh_and_status(cfg: Config, write_note, capsys) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "FACTMARK cloud.", sensitivity="cloud")
    write_note(cfg.local_project / "global", "b", "FACTMARK local " + LONG_LOCAL)
    assert cli.main(["recall"]) == 0
    assert "no snapshots" in capsys.readouterr().out
    assert cli.main(["recall", "--refresh"]) == 0
    assert cli.main(["recall", "--refresh", "--scope", "global"]) == 0
    assert cli.main(["recall"]) == 0
    out = capsys.readouterr().out
    assert "global.json: written" in out and "global.json: unchanged" in out and "global.json: ok" in out
    assert "FACTMARK" not in out and "staging" not in out
    assert cli.main(["recall", "--scope", "global"]) == 2
    assert cli.main(["recall", "--refresh", "--scope", "../x"]) == 2
    (cfg.recall_dir / "global.json").chmod(0o666)
    assert cli.main(["recall"]) == 1


def test_cli_recall_off(cfg: Config, env: dict[str, str], capsys) -> None:  # type: ignore[no-untyped-def]
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "config.toml").write_text("[recall]\nsnapshots = false\n", encoding="utf-8")
    assert cli.main(["recall", "--refresh"]) == 0
    assert "off" in capsys.readouterr().out


def _hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cwd: Path) -> dict[str, Any]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(cwd)})))
    assert cli.main(["brief", "--hook"]) == 0
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


def test_brief_hook_refreshes_global_and_this_project(
    cfg: Config, tmp_path: Path, write_note, monkeypatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "A fact.", sensitivity="cloud")
    write_note(cfg.cloud_project / "projects" / "shop", "s", "Shop fact.", sensitivity="cloud")
    (cfg.cloud_project / "projects" / "other").mkdir(parents=True)
    out = _hook(monkeypatch, capsys, _repo(tmp_path))
    assert "A fact." in out["hookSpecificOutput"]["additionalContext"]
    assert sorted(p.name for p in cfg.recall_dir.iterdir()) == ["global.json", "shop.json"]
    assert _tier(_read(cfg, "shop"), "cloud") == ["memory/global/a.md", "memory/projects/shop/s.md"]
    # a folder whose project has no notes folder refreshes only global
    _hook(monkeypatch, capsys, _repo(tmp_path, "newthing"))
    assert not (cfg.recall_dir / "newthing.json").exists()
    assert cli.main(["brief", "--cwd", str(_repo(tmp_path))]) == 0


def test_brief_hook_survives_a_failing_refresh(
    cfg: Config, tmp_path: Path, write_note, monkeypatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    write_note(cfg.cloud_project / "global", "a", "A fact.", sensitivity="cloud")

    def boom(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(recall, "refresh", boom)
    out = _hook(monkeypatch, capsys, tmp_path)
    assert "A fact." in out["hookSpecificOutput"]["additionalContext"]
    assert "recall snapshots not refreshed (OSError)" in out["systemMessage"]
    assert cli.main(["brief", "--cwd", str(tmp_path)]) == 0
    assert "not refreshed: OSError" in capsys.readouterr().err


def _ok(**_: Any) -> Any:
    return SimpleNamespace(status="ok", message="", lines=[], commits=[], counts={})


@pytest.mark.parametrize(
    ("target", "argv"),
    [
        ((migrate_apply, "apply"), ["migrate", "--apply", "plan.json"]),
        ((review, "apply"), ["review", "apply", "--accept", "1"]),
    ],
)
def test_store_writes_refresh_every_snapshot(
    cfg: Config, write_note, monkeypatch, capsys, target, argv
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(*target, lambda *a, **k: _ok())
    write_note(cfg.cloud_project / "projects" / "shop", "s", "Shop fact.", sensitivity="cloud")
    assert cli.main([*argv, "--dry-run"]) == 0
    assert not cfg.recall_dir.exists()
    assert cli.main(argv) == 0
    assert sorted(p.name for p in cfg.recall_dir.iterdir()) == ["global.json", "shop.json"]
    assert "recall snapshots: 2 written" in capsys.readouterr().err

    def boom(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(recall, "refresh", boom)
    assert cli.main(argv) == 0  # the store change succeeded; the refresh only warns
    assert "recall snapshots not refreshed (OSError)" in capsys.readouterr().err
