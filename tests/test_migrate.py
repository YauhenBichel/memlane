"""migrate --plan on a made-up Claude Code projects folder: read-only, every file covered."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

from memlane import cli, migrate, scan

ROOT = Path(__file__).resolve().parent.parent
SECRET = "API_" + "KEY=" + "abcdefghijklmnop" + "qrstuvwx"  # built at run time; made up
SHARED = "Prefers short answers with the command first, then one line of why."


def _fact(folder: Path, name: str, body: str, kind: str = "project") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.md"
    path.write_text(f"---\nname: {name}\ntype: {kind}\n---\n{body}\n", encoding="utf-8")
    return path


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Two repos and one folder whose repo is gone, under tmp_path/root."""
    root = tmp_path / "root"
    for repo in ("work/shop", "work/cafe"):
        (root / repo / ".git").mkdir(parents=True)
    projects = tmp_path / "projects"
    shop = projects / "-work-shop" / "memory"
    cafe = projects / "-work-cafe" / "memory"
    gone = projects / "-gone-place" / "memory"
    _fact(shop, "build", "The shop service builds with make all and serves on port 8080.")
    _fact(shop, "style", SHARED, kind="feedback")
    _fact(shop, "token", f"Do not lose this: {SECRET}")
    (shop / "MEMORY.md").write_text("- [Build](build.md)\n- [Old](old-note.md)\n", encoding="utf-8")
    (shop / "notes.txt").write_text("plain text\n", encoding="utf-8")
    (shop / "link.md").symlink_to(shop / "build.md")
    _fact(cafe, "style", SHARED, kind="feedback")
    _fact(cafe, "build-near", "The shop service builds with make all and serves on port 8081.")
    (cafe / "loose.md").write_text("No frontmatter here, only a plain sentence of text.\n", encoding="utf-8")
    _fact(gone, "orphan", "An orphaned project fact without a known repository.")
    (projects / "no-memory-folder").mkdir()
    return projects


def _snapshot(folder: Path) -> dict[str, tuple[str, int]]:
    out = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            out[str(path)] = (migrate.sha256_file(path), path.stat().st_mtime_ns)
    return out


def _plan(source: Path) -> migrate.Plan:
    decoder = migrate.FolderDecoder(source.parent / "root")
    return migrate.make_plan(
        source, scan.Scanner(use_detect_secrets=False), {}, decoder, created="2026-01-01"
    )


def test_plan_covers_every_file(source: Path) -> None:
    plan = _plan(source)
    on_disk = sum(1 for p in source.rglob("*") if p.is_file() or p.is_symlink())
    counts = plan.counts()
    assert counts["files"] == on_disk == 10
    assert counts["covered"]
    assert counts["categories"] == {
        "fact": 6,
        "fact-no-frontmatter": 1,
        "index": 1,
        "skipped-not-md": 1,
        "skipped-symlink": 1,
    }
    assert counts["refused"] == 1
    assert counts["undecoded_folders"] == 1
    assert counts["index_missing_links"] == 1


def test_scopes_duplicates_and_targets(source: Path) -> None:
    plan = _plan(source)
    by = {(e.folder, e.file): e for e in plan.entries}
    assert plan.folders["-work-shop"] == "shop"
    assert plan.folders["-gone-place"] == ""
    style_a, style_b = by[("-work-shop", "style.md")], by[("-work-cafe", "style.md")]
    assert style_a.group == style_b.group >= 0
    assert style_a.scope == style_b.scope == "global"
    assert sorted([style_a.target, style_b.target])[1] == "memory/global/style.md"
    assert sorted([style_a.target, style_b.target])[0].startswith("(merged into")
    near = by[("-work-cafe", "build-near.md")]
    build = by[("-work-shop", "build.md")]
    assert near.group == build.group >= 0  # near duplicate (difflib >= 0.9)
    assert build.scope == "project:shop"
    orphan = by[("-gone-place", "orphan.md")]  # a project fact whose repo is gone never turns global
    assert orphan.scope == migrate.UNSCOPED
    assert orphan.target == "memory/inbox/unscoped/orphan.md"
    assert plan.counts()["unscoped_facts"] == 1
    token = by[("-work-shop", "token.md")]
    assert token.refused and not token.target
    targets = [e.target for e in plan.entries if e.target and not e.target.startswith("(")]
    assert len(targets) == len(set(targets))


def test_originals_are_never_changed(source: Path, tmp_path: Path) -> None:
    before = _snapshot(source)
    plan = _plan(source)
    written = migrate.write_plan(plan, tmp_path / "out")
    assert _snapshot(source) == before
    for path in written:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = json.loads(written[0].read_text())
    assert data["counts"]["covered"] is True


def test_plan_is_refused_inside_the_source(source: Path) -> None:
    with pytest.raises(ValueError):
        migrate.write_plan(_plan(source), source / "-work-shop" / "plan")


def test_cli_plan(source: Path, tmp_path: Path, env: dict[str, str], capsys) -> None:  # type: ignore[no-untyped-def]
    out = tmp_path / "cli-out"
    assert cli.main(["migrate", "--plan", "--source", str(source), "--out", str(out)]) == 0
    assert "files: 10" in capsys.readouterr().out
    assert cli.main(["migrate"]) == 2


def test_folder_decoder(tmp_path: Path) -> None:
    (tmp_path / "a.b" / "c-d" / "e").mkdir(parents=True)
    (tmp_path / "a-b").mkdir()
    decoder = migrate.FolderDecoder(tmp_path)
    assert decoder.decode("-a-b-c-d-e") == tmp_path / "a.b" / "c-d" / "e"
    assert decoder.decode("-a-b") in (tmp_path / "a-b", tmp_path / "a.b")
    assert decoder.decode("-nope") is None


def _guard():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("privacy_guard", ROOT / "tools" / "privacy_guard.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["privacy_guard"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "line",
    [
        "  - **The Shop** uses   port 8080 for its API  ",
        "> `make all` builds everything here",
        "# Heading line here ok",
        "x",
    ],
)
def test_fingerprints_match_the_guard(line: str, source: Path, tmp_path: Path) -> None:
    guard = _guard()
    assert migrate.MIN_FACT_LINE == guard.MIN_FACT_LINE
    assert migrate.normalize_line(line) == guard.normalize_fact_line(line)


def test_fact_line_hashes_feed_the_guard(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(source)
    written = migrate.write_plan(plan, tmp_path / "out")
    hashes = next(p for p in written if p.name.startswith("fact-lines"))
    guard = _guard()
    monkeypatch.setenv("MEMLANE_GUARD_HASHES", str(hashes))
    checker = guard.Guard([], set(), guard.load_hashes())
    leaked = "The shop service builds with make all and serves on port 8080."
    assert checker.check_line("README.md", 1, leaked)
    assert not checker.check_line("README.md", 1, "A completely different sentence of text.")


def test_feedback_from_an_unknown_folder_is_global(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    _fact(projects / "-gone-place" / "memory", "tone", "Answer in short plain sentences.", kind="feedback")
    plan = migrate.make_plan(
        projects, scan.Scanner(use_detect_secrets=False), {}, migrate.FolderDecoder(tmp_path / "root")
    )
    assert plan.entries[0].scope == "global"
    assert plan.counts()["unscoped_facts"] == 0


def _scope_of(tmp_path: Path, folder: str, body: str) -> str:
    """Scope of one feedback fact in `folder`, with two made-up repos `alpha` and `bravo`."""
    root = tmp_path / "root"
    for repo in ("work/alpha", "work/bravo"):
        (root / repo / ".git").mkdir(parents=True, exist_ok=True)
    projects = tmp_path / "projects"
    _fact(projects / folder / "memory", "tone", body, kind="feedback")
    plan = migrate.make_plan(
        projects, scan.Scanner(use_detect_secrets=False), {}, migrate.FolderDecoder(root)
    )
    return plan.entries[0].scope


def test_feedback_naming_only_another_project_is_global(tmp_path: Path) -> None:
    assert _scope_of(tmp_path, "-work-alpha", "In BRAVO, run the linter before every commit.") == "global"


def test_feedback_naming_its_own_project_stays_with_it(tmp_path: Path) -> None:
    body = "In Alpha (and bravo), run the linter before every commit."
    assert _scope_of(tmp_path, "-work-alpha", body) == "project:alpha"


def test_short_slugs_never_count_as_a_mention() -> None:
    assert not migrate._mentions("the ui must stay quiet", "ui")
    assert migrate._mentions("the Alpha ui", "alpha")


def test_a_merge_group_across_folders_is_global_even_when_it_names_the_project(tmp_path: Path) -> None:
    root = tmp_path / "root"
    for repo in ("work/alpha", "work/bravo"):
        (root / repo / ".git").mkdir(parents=True)
    projects = tmp_path / "projects"
    body = "In alpha, run the linter before every commit and keep commits small."
    _fact(projects / "-work-alpha" / "memory", "lint", body, kind="feedback")
    _fact(projects / "-work-bravo" / "memory", "lint", body, kind="feedback")
    plan = migrate.make_plan(
        projects, scan.Scanner(use_detect_secrets=False), {}, migrate.FolderDecoder(root)
    )
    assert len({e.group for e in plan.entries}) == 1 and plan.entries[0].group >= 0
    assert {e.scope for e in plan.entries} == {"global"}


def test_near_duplicates_compare_words() -> None:
    a = "the shop service builds with make all and serves on port 8080".split()
    assert migrate._similar(a, a[:-1] + ["8081"])
    assert not migrate._similar(a, "the cafe app deploys with helm and listens on port 9000 today".split())
    assert not migrate._similar([], a)
