"""migrate --apply and --verify (P2) on a made-up Claude Code projects folder and a store without
Basic Memory. Every fact, path and name here is made up."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from memlane import bm, brief, cli, frontmatter, migrate, migrate_apply, review, scan
from memlane.config import Config

SECRET = "API_" + "KEY=" + "abcdefghijklmnop" + "qrstuvwx"  # built at run time; made up
SHARED = "Prefers short answers with the command first, then one line of why."
BUILD = "The shop service builds with make all and serves on port 8080."
CAFE = "The cafe app keeps its menu in a single YAML file that the build reads."
ORPHAN = "An orphaned project fact without a known repository anywhere."
PRIVATE = "The cafe staging box answers on a made-up name only on the home network."


def _fact(folder: Path, name: str, body: str, kind: str = "project", description: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.md"
    extra = f"description: {description}\n" if description else ""
    path.write_text(f"---\nname: {name}\ntype: {kind}\n{extra}---\n{body}\n", encoding="utf-8")
    return path


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Two repos and a folder whose repo is gone; a duplicate, a secret, an index and a stray file."""
    root = tmp_path / "root"
    for repo in ("work/shop", "work/cafe"):
        (root / repo / ".git").mkdir(parents=True)
    projects = tmp_path / "projects"
    shop = projects / "-work-shop" / "memory"
    cafe = projects / "-work-cafe" / "memory"
    gone = projects / "-gone-place" / "memory"
    _fact(shop, "build", BUILD, description="How the shop builds")
    _fact(shop, "style", SHARED, kind="feedback")
    _fact(shop, "token", f"Do not lose this: {SECRET}")
    (shop / "MEMORY.md").write_text("- [Build](build.md)\n", encoding="utf-8")
    (shop / "notes.txt").write_text("plain text\n", encoding="utf-8")
    _fact(cafe, "style", SHARED, kind="feedback")
    _fact(cafe, "menu", CAFE)
    _fact(cafe, "staging", PRIVATE)
    _fact(gone, "orphan", ORPHAN)
    return projects


def scanner() -> scan.Scanner:
    return scan.Scanner(use_detect_secrets=False)


def write_plan(source: Path, out: Path, edit: Any = None) -> Path:
    """Plan the source, let `edit(data)` play the owner, write plan-2026-01-01.json under `out`."""
    plan = migrate.make_plan(
        source, scanner(), {}, migrate.FolderDecoder(source.parent / "root"), created="2026-01-01"
    )
    migrate.write_plan(plan, out)
    path = out / "plan-2026-01-01.json"
    if edit is not None:
        data = json.loads(path.read_text(encoding="utf-8"))
        edit(data)
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


def entry(data: dict[str, Any], folder: str, file: str) -> dict[str, Any]:
    return next(e for e in data["entries"] if e["folder"] == folder and e["file"] == file)


def mark_local(data: dict[str, Any]) -> None:
    entry(data, "-work-cafe", "staging.md")["sensitivity"] = "local"


def snapshot(folder: Path) -> dict[str, tuple[str, int, int]]:
    """Every file under folder: hash, mtime and mode, to prove nothing was touched."""
    out = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            st = path.stat()
            out[str(path.relative_to(folder))] = (migrate.sha256_file(path), st.st_mtime_ns, st.st_mode)
    return out


class Recorder:
    """A runner that records every command and runs only git (never bm)."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], env: Any) -> bm.Result:
        self.calls.append(argv)
        assert argv[0] == "git"
        return bm.run(argv, env)


@pytest.fixture
def plan_dir(tmp_path: Path) -> Path:
    return tmp_path / "state" / "migrate"


def git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True)  # noqa: S603, S607
    return done.stdout


@pytest.fixture
def git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A made-up committer; no system or global git config (no signing, no hooks)."""
    for key, value in {
        "GIT_AUTHOR_NAME": "alice",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_COMMITTER_NAME": "alice",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }.items():
        monkeypatch.setenv(key, value)


def init_git(project: Path) -> None:
    git(project, "init", "-q")
    git(project, "commit", "-q", "--allow-empty", "-m", "init")


def meta_of(path: Path) -> dict[str, Any]:
    return frontmatter.parse(path.read_text(encoding="utf-8"))[0]


# --- apply and verify ---------------------------------------------------------------------------


def test_apply_writes_every_planned_note_and_verify_passes(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir, mark_local)
    before = snapshot(source)
    runner = Recorder()
    done = migrate_apply.apply(cfg, plan, scanner(), runner=runner)
    assert done.status == "ok", done.message
    assert done.counts == {"write": 5, "refused": 1}
    assert snapshot(source) == before  # the originals: same bytes, same mtime, same mode
    assert all(call[0] == "git" for call in runner.calls)  # no Basic Memory here, so no bm call

    shop = cfg.cloud_project / "projects" / "shop" / "build.md"
    m = meta_of(shop)
    assert m["scope"] == "project:shop"
    assert m["sensitivity"] == "cloud"
    assert m["source"] == str(source / "-work-shop" / "memory" / "build.md")
    assert m["source_sha256"] == migrate.sha256_file(Path(m["source"]))
    assert m["created"] == "2026-01-01"
    assert m["title"] == "build"
    assert m["permalink"] == "projects/shop/build"
    assert m["type"] == "fact"
    assert m["description"] == "How the shop builds"
    assert frontmatter.parse(shop.read_text(encoding="utf-8"))[1].strip() == BUILD

    merged = meta_of(cfg.cloud_project / "global" / "style.md")
    assert merged["scope"] == "global"
    assert merged["type"] == "rule"
    assert merged["source"] == str(source / "-work-cafe" / "memory" / "style.md")
    assert merged["merged_from"] == [str(source / "-work-shop" / "memory" / "style.md")]

    local = cfg.local_project / "projects" / "cafe" / "staging.md"
    assert meta_of(local)["sensitivity"] == "local"
    assert not (cfg.cloud_project / "projects" / "cafe" / "staging.md").exists()
    assert (cfg.cloud_project / "inbox" / "unscoped" / "orphan.md").is_file()

    written = [p.read_text(encoding="utf-8") for p in cfg.store.rglob("*.md")]
    assert len(written) == 5
    assert not any("Do not lose this" in text for text in written)  # refused: never written
    assert not any(p.name == "MEMORY.md" for p in cfg.store.rglob("*.md"))
    assert all(oct(p.stat().st_mode)[-3:] == "600" for p in cfg.store.rglob("*.md"))
    assert not any(".tmp" in p.name for p in cfg.store.rglob("*"))
    assert any("#" in line and "local note" in line for line in done.lines)
    assert not any("staging" in line for line in done.lines)  # a local note is named by number only

    checked = migrate_apply.verify(cfg, plan)
    assert checked.ok, checked.lines
    assert checked.counts["notes_ok"] == 5
    assert snapshot(source) == before


def test_without_git_and_bm_the_notes_are_written_and_not_committed(
    cfg: Config, source: Path, plan_dir: Path
) -> None:
    done = migrate_apply.apply(cfg, write_plan(source, plan_dir, mark_local), scanner(), runner=Recorder())
    assert sorted(done.commits) == [
        "memory-local: not a git repository, nothing committed",
        "memory: not a git repository, nothing committed",
    ]


def test_one_commit_per_store_project(cfg: Config, source: Path, plan_dir: Path, git_env: None) -> None:
    for project in (cfg.cloud_project, cfg.local_project):
        init_git(project)
    done = migrate_apply.apply(cfg, write_plan(source, plan_dir, mark_local), scanner())
    assert done.status == "ok"
    for project, n in ((cfg.cloud_project, 4), (cfg.local_project, 1)):
        assert git(project, "rev-list", "--count", "HEAD").strip() == "2"
        assert git(project, "status", "--porcelain") == ""
        message = git(project, "log", "-1", "--format=%B")
        assert message.startswith(f"memlane migrate: {n} note(s) from plan-2026-01-01.json")
        assert "staging" not in message  # counts by scope, never fact names


def test_the_reindex_runs_once_for_the_changed_projects(
    cfg: Config, source: Path, plan_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[set[str]] = []
    monkeypatch.setattr(
        migrate_apply.observe, "reindex_changed", lambda c, projects, r: seen.append(projects)
    )
    migrate_apply.apply(cfg, write_plan(source, plan_dir, mark_local), scanner(), runner=Recorder())
    assert seen == [{"memory", "memory-local"}]


def test_migrated_notes_are_briefed_in_their_repository_and_seen_by_review(
    cfg: Config, source: Path, plan_dir: Path
) -> None:
    migrate_apply.apply(cfg, write_plan(source, plan_dir, mark_local), scanner(), runner=Recorder())
    shop = source.parent / "root" / "work" / "shop"
    context = brief.build(cfg, shop, scanner()).context
    assert BUILD in context and SHARED in context
    assert PRIVATE not in context and CAFE not in context

    facts = review.load_facts(cfg)
    assert len(facts) == 5
    day = 1767225600.0 + 86400  # 2026-01-02: nothing is stale yet; the unscoped inbox note waits for a scope
    assert [(f.path.name, f.reasons) for f in review.find_candidates(facts, day)] == [
        ("orphan.md", ["unscoped"])
    ]
    (source / "-work-shop" / "memory" / "build.md").write_text("changed later\n", encoding="utf-8")
    changed = review.find_candidates(review.load_facts(cfg), day)
    assert sorted(f.path.name for f in changed) == ["build.md", "orphan.md"]


# --- the safety rules ---------------------------------------------------------------------------


def test_a_source_changed_since_the_plan_is_skipped(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    (source / "-work-cafe" / "memory" / "menu.md").write_text("Edited during the day.\n", encoding="utf-8")
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.status == "ok"
    assert done.counts["skip"] == 1 and done.counts["write"] == 4
    assert any(line.startswith("skipped: memory/projects/cafe/menu.md") for line in done.lines)
    assert not (cfg.cloud_project / "projects" / "cafe" / "menu.md").exists()
    assert "Edited during the day." not in "".join(p.read_text() for p in cfg.store.rglob("*.md"))
    checked = migrate_apply.verify(cfg, plan)
    assert not checked.ok
    assert checked.counts["notes_bad"] == 1 and checked.counts["originals_changed"] == 1


def test_a_changed_member_skips_its_whole_merge_group(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    (source / "-work-shop" / "memory" / "style.md").write_text("Something else now.\n", encoding="utf-8")
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.counts["skip"] == 1
    assert not (cfg.cloud_project / "global" / "style.md").exists()


def test_a_gone_source_is_skipped(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    (source / "-gone-place" / "memory" / "orphan.md").unlink()
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert any("is gone" in line for line in done.lines)
    assert not (cfg.cloud_project / "inbox" / "unscoped" / "orphan.md").exists()


def test_it_never_overwrites_a_different_note(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    mine = cfg.cloud_project / "global" / "style.md"
    mine.write_text("---\ntitle: style\n---\nThe owner's own note.\n", encoding="utf-8")
    before = snapshot(cfg.store)
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.status == "conflict"
    assert done.lines == ["conflict: memory/global/style.md: a different file is already there"]
    assert snapshot(cfg.store) == before  # nothing at all was written
    assert cli.main(["migrate", "--apply", str(plan)]) == 1


def test_a_second_apply_changes_nothing(cfg: Config, source: Path, plan_dir: Path, git_env: None) -> None:
    init_git(cfg.cloud_project)
    plan = write_plan(source, plan_dir)
    first = migrate_apply.apply(cfg, plan, scanner())
    assert first.counts == {"write": 5, "refused": 1}
    head = git(cfg.cloud_project, "rev-parse", "HEAD")
    before = snapshot(cfg.store)
    again = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert again.status == "ok"
    assert again.counts == {"same": 5, "refused": 1}
    assert again.changed == {} and again.commits == []
    assert snapshot(cfg.store) == before
    assert git(cfg.cloud_project, "rev-parse", "HEAD") == head
    assert migrate_apply.verify(cfg, plan).ok


def test_dry_run_writes_nothing(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    before = snapshot(cfg.store)
    runner = Recorder()
    done = migrate_apply.apply(cfg, plan, scanner(), dry_run=True, runner=runner)
    assert done.status == "ok"
    assert done.lines[-1] == "dry run: nothing was written"
    assert sum(line.startswith("would write: ") for line in done.lines) == 5
    assert snapshot(cfg.store) == before
    assert runner.calls == []


def test_a_note_with_a_scan_hit_is_not_written(cfg: Config, source: Path, plan_dir: Path) -> None:
    def unrefuse(data: dict[str, Any]) -> None:  # an owner who clears a refusal by mistake
        entry(data, "-work-shop", "token.md")["refused"] = []

    done = migrate_apply.apply(cfg, write_plan(source, plan_dir, unrefuse), scanner(), runner=Recorder())
    assert any(line.startswith("skipped: memory/projects/shop/token.md: scan hit") for line in done.lines)
    assert not (cfg.cloud_project / "projects" / "shop" / "token.md").exists()


# --- the owner's edits and bad plans ------------------------------------------------------------


def test_the_scope_in_the_plan_decides_the_folder(cfg: Config, source: Path, plan_dir: Path) -> None:
    def edit(data: dict[str, Any]) -> None:
        entry(data, "-work-cafe", "menu.md")["scope"] = "global"
        entry(data, "-gone-place", "orphan.md")["scope"] = "project:shop"

    plan = write_plan(source, plan_dir, edit)
    migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert meta_of(cfg.cloud_project / "global" / "menu.md")["scope"] == "global"
    assert meta_of(cfg.cloud_project / "projects" / "shop" / "orphan.md")["scope"] == "project:shop"
    assert migrate_apply.verify(cfg, plan).ok


def test_a_group_the_owner_splits_gives_two_notes(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir, lambda data: data.update(groups={}))
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.counts["write"] == 6
    assert sorted(p.name for p in (cfg.cloud_project / "global").iterdir()) == ["style-2.md", "style.md"]
    assert migrate_apply.verify(cfg, plan).ok


@pytest.mark.parametrize(
    ("folder", "file", "key", "value", "message"),
    [
        ("-work-shop", "build.md", "scope", "project:../x", "bad scope"),
        ("-work-shop", "build.md", "sensitivity", "public", "sensitivity must be"),
        ("-work-shop", "build.md", "file", "../../escape.md", "bad file"),
    ],
)
def test_a_bad_plan_changes_nothing(
    cfg: Config, source: Path, plan_dir: Path, folder: str, file: str, key: str, value: str, message: str
) -> None:
    plan = write_plan(source, plan_dir, lambda data: entry(data, folder, file).update({key: value}))
    before = snapshot(cfg.store)
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.status == "error" and message in done.message
    assert snapshot(cfg.store) == before


def test_a_store_inside_the_source_is_refused(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir, lambda data: data.update(source=str(cfg.store.parent)))
    done = migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    assert done.status == "error" and "contain each other" in done.message


def test_an_uninitialised_store_is_refused(env: dict[str, str], source: Path, plan_dir: Path) -> None:
    from memlane import config

    done = migrate_apply.apply(config.load(env), write_plan(source, plan_dir), scanner(), runner=Recorder())
    assert done.status == "error" and "memlane init" in done.message


# --- verify catches what went wrong -------------------------------------------------------------


def test_verify_catches_an_edited_note_and_a_refused_fact(cfg: Config, source: Path, plan_dir: Path) -> None:
    plan = write_plan(source, plan_dir)
    migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    note = cfg.cloud_project / "projects" / "shop" / "build.md"
    note.write_text(note.read_text(encoding="utf-8") + "One more line.\n", encoding="utf-8")
    sneaked = cfg.cloud_project / "global" / "token.md"
    sneaked.write_text(
        f"---\nsource: {source / '-work-shop' / 'memory' / 'token.md'}\n---\nx\n", encoding="utf-8"
    )
    checked = migrate_apply.verify(cfg, plan)
    assert not checked.ok
    assert "note memory/projects/shop/build.md: its content is not what the plan gives" in checked.lines
    assert checked.counts["refused_in_store"] == 1


def test_verify_catches_a_missing_original_and_a_note_in_the_wrong_project(
    cfg: Config, source: Path, plan_dir: Path
) -> None:
    plan = write_plan(source, plan_dir)
    migrate_apply.apply(cfg, plan, scanner(), runner=Recorder())
    (source / "-work-shop" / "memory" / "MEMORY.md").unlink()
    edited = write_plan(source, plan_dir.parent / "again", mark_local)
    checked = migrate_apply.verify(cfg, edited)
    assert not checked.ok
    assert checked.counts["notes_bad"] == 1  # the planned local note is not in memory-local/
    assert checked.counts.get("originals_missing", 0) == 0  # the new plan no longer lists MEMORY.md
    assert migrate_apply.verify(cfg, plan).counts["originals_missing"] == 1


# --- the command line ---------------------------------------------------------------------------


def test_cli_apply_and_verify(cfg: Config, source: Path, plan_dir: Path, capsys: Any) -> None:
    plan = write_plan(source, plan_dir)
    assert cli.main(["migrate", "--apply", str(plan), "--dry-run"]) == 0
    assert not list(cfg.store.rglob("*.md"))
    assert cli.main(["migrate", "--apply", str(plan)]) == 0
    assert cli.main(["migrate", "--verify", str(plan)]) == 0
    out = capsys.readouterr()
    assert "notes_ok: 5" in out.out and "verify: ok" in out.err
    assert cli.main(["migrate", "--dry-run"]) == 2
    assert cli.main(["migrate", "--verify", str(plan) + ".missing"]) == 1
    with pytest.raises(SystemExit):
        cli.main(["migrate", "--plan", "--apply", str(plan)])
