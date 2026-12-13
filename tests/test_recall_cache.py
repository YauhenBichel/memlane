"""Recall refresh speed (row 160): one scan per fact per refresh, the clean-verdict cache, and the
brief path. Every fact here is made up; every store lives under tmp_path.

The cache may only ever save a scan of a text it has already seen clean under the same rules:
a changed text, a flagged text, other rules or a cache file that is not private all mean a scan.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from memlane import cli, recall, scan, state
from memlane.config import Config

SECRET_LINE = "DB_" + "PASSWORD=" + "hunter2" + "correcthorse"  # built at run time; made up
ROOT = Path(__file__).resolve().parent.parent


def _tier(data: dict[str, Any], tier: str) -> list[str]:
    return [f["id"] for f in data["tiers"][tier]]


def _read(cfg: Config, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((cfg.recall_dir / f"{name}.json").read_text(encoding="utf-8"))
    return data


def _repo(tmp_path: Path, name: str = "shop") -> Path:
    repo = tmp_path / "work" / name
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    return repo


def _hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cwd: Path) -> dict[str, Any]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(cwd)})))
    assert cli.main(["brief", "--hook"]) == 0
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


# --- the brief path scans too ------------------------------------------------------------------


def test_the_brief_path_holds_back_a_flagged_fact_the_briefing_did_not_scan(
    cfg: Config, tmp_path: Path, write_note, monkeypatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    """A flagged fact older than the last scan is not quarantined by `brief`; the snapshots that
    `brief` refreshes must still leave it out (before row 160 they were written without a scan)."""
    old = time.time() - 3600
    g = cfg.cloud_project / "global"
    write_note(g, "leak", f"Config: {SECRET_LINE}", mtime=old, sensitivity="cloud")
    write_note(g, "fine", "A fine fact.", mtime=old, sensitivity="cloud")
    write_note(cfg.cloud_project / "projects" / "shop", "s", "Shop fact.", mtime=old, sensitivity="cloud")
    state.save(cfg.state_dir, {"last_scan_at": time.time()})  # the briefing scans nothing
    monkeypatch.setattr(scan, "detect_secrets_available", lambda: False)
    _hook(monkeypatch, capsys, _repo(tmp_path))
    assert (g / "leak.md").exists()  # not quarantined: it did not change since the last scan
    for name in ("global", "shop"):
        assert "memory/global/leak.md" not in _tier(_read(cfg, name), "cloud")
        assert "memory/global/fine.md" in _tier(_read(cfg, name), "cloud")


# --- the cache ---------------------------------------------------------------------------------


class Counting(scan.Scanner):
    """The vendored rules only (fast and offline), counting what it scans."""

    def __init__(self, extra_rules: Any = ()) -> None:
        super().__init__(extra_rules, use_detect_secrets=False)
        self.calls = 0

    def scan_text(self, text: str) -> list[Any]:
        self.calls += 1
        return super().scan_text(text)


def _store(cfg: Config, write_note) -> Path:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    write_note(g, "leak", f"Config: {SECRET_LINE}", sensitivity="cloud", reviewed="2026-12-01")
    write_note(g, "fine", "A fine fact about the build cache.", sensitivity="cloud")
    write_note(
        cfg.local_project / "global", "box", "The box keeps its keys in a drawer.", sensitivity="local"
    )
    for slug in ("shop", "lab"):
        write_note(
            cfg.cloud_project / "projects" / slug, "p", f"The {slug} deploys on Fridays.", sensitivity="cloud"
        )
    return g


def _cache(cfg: Config) -> Path:
    return cfg.state_dir / recall.CACHE_FILE


def test_a_warm_refresh_scans_nothing_and_writes_the_same(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    first = Counting()
    one = recall.refresh(cfg, first)
    assert first.calls == 4  # leak, fine, two projects: global facts once, not once per scope
    assert (one.scanned, one.cached, one.held_back) == (4, 0, 3)  # the leak, in all three snapshots
    snapshots = {p.name: p.read_bytes() for p in cfg.recall_dir.iterdir()}
    again = Counting()
    two = recall.refresh(cfg, again)
    assert again.calls == 1  # only the flagged fact: its verdict is never cached
    assert (two.scanned, two.cached, two.held_back) == (1, 3, 3)
    assert two.unchanged == 3
    assert {p.name: p.read_bytes() for p in cfg.recall_dir.iterdir()} == snapshots
    assert "scan: 1 fact(s) scanned, 3 known clean" in two.lines


def test_an_edited_fact_is_scanned_again_even_with_the_same_mtime(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = _store(cfg, write_note)
    recall.refresh(cfg, Counting())
    fine = g / "fine.md"
    st = fine.stat()
    fine.write_text(fine.read_text(encoding="utf-8").replace("build cache.", f"build cache. {SECRET_LINE}"))
    os.utime(fine, ns=(st.st_atime_ns, st.st_mtime_ns))  # nothing but the text tells
    scanner = Counting()
    result = recall.refresh(cfg, scanner)
    assert scanner.calls == 2  # the edited fact and the flagged one
    for name in ("global", "shop", "lab"):
        data = _read(cfg, name)
        assert "memory/global/fine.md" not in _tier(data, "cloud")
        assert "memory/global/fine.md" not in _tier(data, "cloud_reviewed")
    assert result.held_back == 6


def test_a_flagged_fact_is_never_cached(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    for _ in range(3):
        recall.refresh(cfg, Counting())
    data = json.loads(_cache(cfg).read_bytes())
    assert len(data["clean"]) == 3
    flagged = f"leak: Config: {SECRET_LINE}"
    assert _probe(cfg).clean(f"{flagged}\n{flagged} (note: leak)") is False
    fine = "fine: A fine fact about the build cache."
    assert _probe(cfg).clean(f"{fine}\n{fine} (note: fine)") is True


def _probe(cfg: Config) -> recall.ScanCache:
    return recall.ScanCache.load(cfg.state_dir, Counting())


def _forge(cfg: Config, texts: list[str], identity: str | None = None, mode: int = 0o600) -> None:
    """A cache file that claims these texts are clean (what a bug or a tamperer could write)."""
    who = Counting().identity if identity is None else identity
    probe = recall.ScanCache(_cache(cfg), who)
    for text in texts:
        probe.remember_clean(text)
    assert probe.save(prune=False)
    os.chmod(_cache(cfg), mode)


@pytest.mark.parametrize(
    "spoil",
    ["group-readable", "other-scanner", "not-json", "bad-hash", "symlink", "other-owner", "directory"],
)
def test_a_cache_that_is_not_ours_and_private_is_ignored(
    cfg: Config, write_note, tmp_path: Path, spoil: str
) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    flagged = f"leak: Config: {SECRET_LINE}"
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    uid = None
    if spoil == "group-readable":
        _forge(cfg, [flagged], mode=0o640)
    elif spoil == "other-scanner":
        _forge(cfg, [flagged], identity="0" * 64)
    elif spoil == "not-json":
        _cache(cfg).write_text("{", encoding="utf-8")
        os.chmod(_cache(cfg), 0o600)
    elif spoil == "bad-hash":
        _forge(cfg, [flagged])
        data = json.loads(_cache(cfg).read_bytes())
        data["clean"].append("not-a-hash")
        _cache(cfg).write_text(json.dumps(data), encoding="utf-8")
    elif spoil == "symlink":
        _forge(cfg, [flagged])
        real = tmp_path / "elsewhere"
        _cache(cfg).rename(real)
        _cache(cfg).symlink_to(real)
    elif spoil == "other-owner":
        _forge(cfg, [flagged])
        uid = os.getuid() + 1
    else:
        _cache(cfg).mkdir()
    loaded = recall.ScanCache.load(cfg.state_dir, Counting(), uid=uid)
    assert len(loaded) == 0 and not loaded.clean(flagged)
    if uid is None:
        result = recall.refresh(cfg, Counting())  # the refresh scans, and never fails on the cache
        assert result.status == "ok" and result.errors == 0
        assert "memory/global/leak.md" not in _tier(_read(cfg, "global"), "cloud")


def test_a_forged_entry_cannot_outlive_a_rule_or_version_change(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    """Entries are keyed by the scanner's identity: new rules (or a new memlane or detect-secrets)
    find none of the old ones, so every fact is scanned under the new rules."""
    g = cfg.cloud_project / "global"
    write_note(g, "plan", "The plan codename is bluefinch for the launch.", sensitivity="cloud")
    recall.refresh(cfg, Counting())
    assert "memory/global/plan.md" in _tier(_read(cfg, "global"), "cloud")
    rule = {"id": "USER001", "title": "codename", "patterns": ["bluefinch"]}
    strict = Counting([rule])
    assert strict.identity != Counting().identity
    result = recall.refresh(cfg, strict)
    assert strict.calls == 1 and result.held_back == 1
    assert "memory/global/plan.md" not in _tier(_read(cfg, "global"), "cloud")


def test_identity_covers_memlane_and_detect_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    base = scan.Scanner(use_detect_secrets=False).identity
    monkeypatch.setattr(scan, "__version__", "0.0.0")
    assert scan.Scanner(use_detect_secrets=False).identity != base
    monkeypatch.undo()
    monkeypatch.setattr(scan, "_detect_secrets_version", lambda: "9.9.9")
    monkeypatch.setattr(scan, "detect_secrets_available", lambda: True)
    with_ds = scan.Scanner().identity
    monkeypatch.setattr(scan, "_detect_secrets_version", lambda: "9.9.8")
    assert scan.Scanner().identity != with_ds != base


def test_the_cache_file_is_private_and_holds_no_fact_text(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    recall.refresh(cfg, Counting())
    path = _cache(cfg)
    assert path.parent == cfg.state_dir and not path.name.endswith(".json")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.state_dir.stat().st_mode) == 0o700
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert set(data) == {"schema", "scanner", "clean"}
    assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for h in data["clean"])
    for word in ("fine", "build", "cache", "shop", "Fridays", "drawer", "PASSWORD", "global"):
        assert word not in raw
    # the hashes are keyed by the scanner: not the plain SHA-256 of any fact text
    plain = hashlib.sha256(b"fine: A fine fact about the build cache.").hexdigest()
    assert plain not in data["clean"]
    assert not list(cfg.recall_dir.glob(".memlane-*"))
    assert sorted(p.name for p in cfg.recall_dir.iterdir()) == ["global.json", "lab.json", "shop.json"]


def test_local_facts_stay_out_of_cloud_tiers_with_a_warm_cache(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    # A local fact never goes through the scan or the cache, even if the cache claims it is clean.
    _forge(cfg, ["box: The box keeps its keys in a drawer."])
    for _ in range(2):
        recall.refresh(cfg, Counting())
        for name in ("global", "shop", "lab"):
            data = _read(cfg, name)
            assert "memory-local/global/box.md" in _tier(data, "local")
            assert "memory-local/global/box.md" not in _tier(data, "cloud") + _tier(data, "cloud_reviewed")
            assert data["fingerprints"]["hashes"] == recall.fingerprints(
                ["box: The box keeps its keys in a drawer."]
            )


def test_a_full_refresh_prunes_and_a_partial_one_keeps(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = _store(cfg, write_note)
    recall.refresh(cfg, Counting())
    (g / "fine.md").unlink()
    recall.refresh(cfg, Counting(), ["lab"])
    assert len(json.loads(_cache(cfg).read_bytes())["clean"]) == 3  # kept: other scopes may use it
    recall.refresh(cfg, Counting())
    assert len(json.loads(_cache(cfg).read_bytes())["clean"]) == 2


def test_a_cache_that_cannot_be_written_only_costs_time(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    _cache(cfg).mkdir()  # os.replace onto a folder fails
    for _ in range(2):
        scanner = Counting()
        result = recall.refresh(cfg, scanner)
        assert result.errors == 0 and result.written + result.unchanged == 3
        assert scanner.calls == 4
    assert not list(cfg.state_dir.glob(".memlane-*"))


def test_no_scanner_means_no_cache(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _store(cfg, write_note)
    result = recall.refresh(cfg)
    assert not _cache(cfg).exists() and result.held_back == 0
    assert not any(line.startswith("scan:") for line in result.lines)


# --- detect-secrets with the entropy plugins off -----------------------------------------------


@pytest.mark.skipif(not scan.detect_secrets_available(), reason="detect-secrets not installed")
def test_switching_the_entropy_plugins_off_finds_the_same() -> None:
    """memlane always dropped the entropy findings; not running those plugins must not change what
    the other plugins find, also inside a long one-line fact as the snapshot carries it."""
    from detect_secrets.core.scan import scan_line
    from detect_secrets.settings import default_settings

    def dropped_after(text: str) -> list[tuple[str, int]]:
        out = []
        with default_settings():
            for number, line in enumerate(text.splitlines(), start=1):
                out += [
                    ("DS:" + s.type.replace(" ", "-"), number)
                    for s in scan_line(line)
                    if s.type not in scan._DS_SKIP
                ]
        return sorted(out)

    shapes = [
        "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # privacy-guard: allow
        "password = 'hunter2correcthorse'",  # privacy-guard: allow
        "-----BEGIN " + "RSA PRIVATE KEY-----",
        "gh" + "p_" + "A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5A1b2C3",
        "xox" + "b-123456789012-1234567890123-abcdefghijklmnopqrstuvwx",
        "commit 3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345",
        "blob QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZnaGlqa2xtbm9w",
        "sec" + "ret = 3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345",
    ]
    filler = "the deploy script checks health before it moves traffic " * 20
    texts = shapes + [f"{filler}{s} {filler}" for s in shapes] + ["\n".join(shapes)]
    scanner = scan.Scanner()
    found = 0
    for text in texts:
        new = sorted((h.rule_id, h.line) for h in scanner._detect_secrets(text))
        assert new == dropped_after(text)
        found += bool(new)
    assert found >= 8


# --- the benchmark at real-store scale -----------------------------------------------------------


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_recall", ROOT / "tools" / "bench_recall.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_recall"] = module
    spec.loader.exec_module(module)
    return module


def test_refresh_at_real_store_scale(cfg: Config) -> None:
    """Row 160's acceptance: about 500 notes of a few KB, 30 scopes, 170 global facts. With the
    cache warm, a full refresh under 2 s and the brief path (global and one project) under 0.2 s."""
    bench = _bench()
    slugs = bench.make_store(cfg, bench.Shape())
    scanner = scan.Scanner(cfg.extra_rules, cfg.detect_secrets)
    cold = recall.refresh(cfg, scanner)
    assert cold.written == 30 and cold.held_back > 0 and cold.errors == 0

    start = time.perf_counter()
    warm = recall.refresh(cfg, scanner)
    full = time.perf_counter() - start
    start = time.perf_counter()
    recall.refresh(cfg, scanner, [recall.GLOBAL, slugs[0]])
    brief_path = time.perf_counter() - start

    assert warm.unchanged == 30 and warm.scanned == bench.Shape().flagged  # only the flagged facts
    assert full < 2.0, f"full refresh {full:.2f} s"
    assert brief_path < 0.2, f"brief-path refresh {brief_path:.3f} s"
