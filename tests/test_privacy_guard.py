"""The repository's own privacy guard (tools/privacy_guard.py). All data here is made up."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("privacy_guard", ROOT / "tools" / "privacy_guard.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["privacy_guard"] = module
    spec.loader.exec_module(module)
    return module


guard_mod = _load_guard()
# Built at run time so this file itself holds no real-looking home path.
HOME = "/" + "Users" + "/zed" + "quist/notes"
ENCODED = "-" + "Users" + "-zedquist-DevBox-thing"


def _guard(terms: list[str] | None = None, ok: set[str] | None = None, hashes: set[str] | None = None):  # type: ignore[no-untyped-def]
    return guard_mod.Guard(terms or [], ok or set(), hashes or set())


def checks(found: list) -> list[str]:  # type: ignore[type-arg]
    return [f.check for f in found]


def test_real_looking_home_paths_are_refused() -> None:
    g = _guard()
    assert checks(g.check_line("a.md", 1, f"see {HOME}")) == ["HOME001"]
    assert checks(g.check_line("a.md", 1, f"folder {ENCODED}")) == ["HOME001"]


@pytest.mark.parametrize("name", ["alice", "you", "<you>", "runner", "<name>"])
def test_placeholder_homes_pass(name: str) -> None:
    assert _guard().check_line("a.md", 1, "/" + "Users/" + name + "/memlane") == []


def test_privacy_rules_apply_and_allow_marker_skips_them() -> None:
    g = _guard()
    secret = "DB_PASSWORD=" + "hunter2correcthorsebattery"
    assert checks(g.check_line("a.py", 1, secret)) == ["PRIV004"]
    assert g.check_line("a.py", 1, secret + "  # privacy-guard: allow") == []
    assert g.check_line("src/memlane/rules/privacy-rules.v1.json", 1, secret) == []


def test_private_terms_are_never_allowed_by_the_marker() -> None:
    g = _guard(["zed quist"], {"zed quist"})
    assert checks(g.check_line("README.md", 3, "by Zed Quist  # privacy-guard: allow")) == ["TERM001"]
    assert g.check_line("LICENSE", 3, "Copyright (c) 2026 Zed Quist") == []


def test_fact_hashes_are_refused() -> None:
    line = "the staging database lives on the blue rack"
    digest = hashlib.sha256(guard_mod.normalize_fact_line(line).encode()).hexdigest()
    g = _guard(hashes={digest})
    assert checks(g.check_line("tests/x.py", 9, "  - " + line.upper() + "  ")) == ["FACT001"]
    assert guard_mod.fact_line_hash("short") is None


def test_terms_file_format(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "terms.txt"
    f.write_text("# comment\nauthorship-ok: Zed Quist\nzq@corp.invalid\n\n")
    monkeypatch.setenv("MEMLANE_GUARD_TERMS", str(f))
    terms, ok = guard_mod.load_terms()
    assert terms == ["zed quist", "zq@corp.invalid"] and ok == {"zed quist"}


def test_repository_is_clean() -> None:
    """The same check CI runs: no tracked file holds a refused line."""
    assert guard_mod.main(["--all"]) == 0
