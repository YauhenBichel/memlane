"""memlane review (P5): candidates, the model step through a fake server, apply with git. All data is made up.

No test opens a socket: the model is a fake transport. Git runs only in repositories under tmp_path.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_model import HARNESS, OLLAMA, FakeTransport, chat_body, harness

from memlane import cli, frontmatter, migrate, observe, review, scan
from memlane.config import Config, ModelConfig
from memlane.model import Response

NOW = time.mktime((2026, 12, 10, 12, 0, 0, 0, 0, -1))
TODAY = "2026-12-10"
SECRET = "API_" + "KEY=" + "abcdefghijklmnop" + "qrstuvwx"  # built at run time; made up

A_TEXT = "The shop service currently runs version 1.4 and listens on port 8080."
B_TEXT = "The shop cache moved in 2024 to the second disk with 3 shards."
C_TEXT = "The shop test suite has 120 tests and runs with make test."
A_NEW = "The shop service runs version 1.6 and listens on port 8080."
C_NEW = "The shop test suite runs with make test."


def scanner() -> scan.Scanner:
    return scan.Scanner(use_detect_secrets=False)


# --- a migrated store ------------------------------------------------------------------------


def _source_fact(folder: Path, name: str, body: str, kind: str = "project") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(f"---\nname: {name}\ntype: {kind}\n---\n{body}\n", encoding="utf-8")


def migrated_store(cfg: Config, tmp_path: Path) -> dict[str, Path]:
    """A synthetic Claude Code projects folder, planned by migrate.make_plan and written to its targets
    the way `migrate --apply` (P2) is expected to: scope, sensitivity, source, source_sha256, created."""
    (tmp_path / "root" / "work" / "shop" / ".git").mkdir(parents=True)
    projects = tmp_path / "projects"
    shop = projects / "-work-shop" / "memory"
    _source_fact(shop, "deploy", A_TEXT)
    _source_fact(shop, "cache", B_TEXT)
    _source_fact(shop, "tests", C_TEXT)
    plan = migrate.make_plan(projects, scanner(), {}, migrate.FolderDecoder(tmp_path / "root"))
    out = {}
    for e in plan.entries:
        if not e.category.startswith("fact") or not e.target.startswith("memory/"):
            continue
        src = projects / e.folder / "memory" / e.file
        meta, body = frontmatter.parse(src.read_text(encoding="utf-8"))
        fields = {
            "title": str(meta["name"]),
            "type": "fact",
            "scope": e.scope,
            "sensitivity": "cloud",
            "source": str(src),
            "source_sha256": e.sha256,
            "created": "2025-06-01",
        }
        target = cfg.store / e.target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter.set_fields(body, fields), encoding="utf-8")
        out[str(meta["name"])] = target
    return out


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
    git(project, "add", "-A")
    git(project, "commit", "-q", "--allow-empty", "-m", "migrated")


def hcfg(cfg: Config, model: ModelConfig = HARNESS) -> Config:
    return dataclasses.replace(cfg, model=model)


# --- a fake model that answers by the facts it was sent --------------------------------------

Decide = Callable[[dict[str, str]], list[dict[str, Any]]]


def ids_by_text(user: str) -> dict[str, str]:
    """Fact text -> its id in the batch, from the prompt memlane sent."""
    found = re.findall(r"^\[(f\d+)\] \([^)]*\) (.*)$", user, re.MULTILINE)
    return {text: fid for fid, text in found}


def model(decide: Decide, explain: Any = None) -> FakeTransport:
    transport: FakeTransport

    def answer() -> Response:
        user = transport.calls[-1][3]["messages"][-1]["content"]
        body = json.dumps({"proposals": decide(ids_by_text(user))})
        return Response(200, {"x-harness-backend": "local"}, chat_body(body))

    transport = harness(explain=explain, chat=answer)
    return transport


def three(ids: dict[str, str]) -> list[dict[str, Any]]:
    """Edit A, delete B, edit C, as in the acceptance test."""
    out = []
    if A_TEXT in ids:
        out.append({"action": "edit", "ids": [ids[A_TEXT]], "new_text": A_NEW, "why": "a newer version"})
    if B_TEXT in ids:
        out.append({"action": "delete", "ids": [ids[B_TEXT]], "why": "the cache is gone"})
    if C_TEXT in ids:
        out.append({"action": "edit", "ids": [ids[C_TEXT]], "new_text": C_NEW, "why": "counts go stale"})
    return out


def chats(t: FakeTransport) -> list[Any]:
    return [c for c in t.calls if c[1].endswith("/chat/completions")]


# --- frontmatter writer ----------------------------------------------------------------------


def test_set_fields_keeps_other_lines_and_replaces_or_adds_keys() -> None:
    text = "---\ntitle: Old one\ntags:\n  - a\n  - b\n# a comment\nscope: global\n---\nBody line.\n"
    out = frontmatter.set_fields(text, {"scope": "project:shop", "reviewed": TODAY, "tags": "x"})
    meta, body = frontmatter.parse(out)
    assert meta == {"title": "Old one", "tags": "x", "scope": "project:shop", "reviewed": TODAY}
    assert "# a comment" in out
    assert body == "Body line.\n"


def test_set_fields_quotes_what_would_not_read_back() -> None:
    out = frontmatter.set_fields("Plain body.\n", {"title": "yes", "why": "a: b #c", "n": " padded"})
    meta, body = frontmatter.parse(out)
    assert meta == {"title": "yes", "why": "a: b #c", "n": " padded"}
    assert body == "Plain body.\n"


def test_replace_body_keeps_the_frontmatter() -> None:
    out = frontmatter.replace_body("---\nscope: global\n---\nold\n", "new text")
    assert out == "---\nscope: global\n---\nnew text\n"


# --- candidates without a model --------------------------------------------------------------


def test_candidate_reasons(cfg: Config, write_note: Any, tmp_path: Path) -> None:
    g = cfg.cloud_project / "global"
    write_note(g, "stale", "Currently the editor is version 2.1.", reviewed="2026-01-02", sensitivity="cloud")
    write_note(
        g, "fresh", "The theme is now version 3.0 everywhere.", reviewed="2026-11-30", sensitivity="cloud"
    )
    write_note(
        g,
        "plain",
        "Answers stay short and start with the command.",
        created="2025-01-01",
        sensitivity="cloud",
    )
    src = tmp_path / "src.md"
    src.write_text("original\n", encoding="utf-8")
    write_note(
        g,
        "moved",
        "A fact that came from a source file.",
        source=str(src),
        source_sha256="0" * 64,
        sensitivity="cloud",
    )
    write_note(
        g,
        "gone",
        "A fact whose source file is gone.",
        source=str(tmp_path / "nope.md"),
        source_sha256="0" * 64,
        sensitivity="cloud",
    )
    write_note(
        cfg.cloud_project / "inbox" / "unscoped",
        "loose",
        "A loose fact with no scope at all here.",
        sensitivity="cloud",
    )
    write_note(cfg.local_project / "global", "tiny", "Short local thing.")
    write_note(cfg.cloud_project / "history" / "shop", "s1", "Session note, version 1.0.", type="session")
    found = {f.rel: f.reasons for f in review.find_candidates(review.load_facts(cfg), NOW)}
    assert found["memory/global/stale.md"] == ["stale:version,now"]
    assert "memory/global/fresh.md" not in found
    assert "memory/global/plain.md" not in found
    assert found["memory/global/moved.md"] == ["source-changed"]
    assert found["memory/global/gone.md"] == ["source-changed"]
    assert found["memory/inbox/unscoped/loose.md"] == ["unscoped"]
    assert found["memory-local/global/tiny.md"] == ["short-local"]
    assert not any("history" in rel for rel in found)


def test_similar_pairs_are_mutual_and_stay_in_one_scope(cfg: Config, write_note: Any) -> None:
    text = "The build runs with make all and the output goes to the dist folder"
    g = cfg.cloud_project / "global"
    write_note(g, "one", text + ".", sensitivity="cloud", reviewed=TODAY)
    write_note(g, "two", text + " always.", sensitivity="cloud", reviewed=TODAY)
    write_note(g, "other", "Tea is better than coffee in the morning for alice.", sensitivity="cloud")
    write_note(
        cfg.cloud_project / "projects" / "shop", "three", text + ".", sensitivity="cloud", reviewed=TODAY
    )
    found = {f.rel: f.reasons for f in review.find_candidates(review.load_facts(cfg), NOW)}
    assert found["memory/global/one.md"] == ["similar:memory/global/two.md:0.93"]
    assert found["memory/global/two.md"] == ["similar:memory/global/one.md:0.93"]
    assert "memory/projects/shop/three.md" not in found
    assert "memory/global/other.md" not in found


def test_volatile_patterns() -> None:
    assert review.volatile("runs on port 8080") == ["port"]
    assert review.volatile("lives in ~/work/shop/notes") == ["path"]
    assert review.volatile("we have 12 servers") == ["count"]
    assert review.volatile("Prefers short answers.") == []


def test_no_model_lists_paths_and_reasons_never_text(
    cfg: Config, write_note: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    write_note(cfg.local_project / "global", "tiny", "Secret-ish local words.")
    write_note(cfg.cloud_project / "global", "stale", A_TEXT, created="2025-01-01", sensitivity="cloud")
    assert cli.main(["review", "propose", "--no-model"]) == 0
    out = capsys.readouterr()
    assert "memory-local/global/tiny.md  [local]  short-local" in out.out
    assert "memory/global/stale.md  [cloud]  stale:version,now,port" in out.out
    assert "local words" not in out.out + out.err and A_TEXT not in out.out + out.err
    assert "2 candidate(s)" in out.err
    assert review.reviews(cfg) == []


# --- propose and apply: the acceptance test --------------------------------------------------


def test_migrated_store_review_accept_2_reject_1(cfg: Config, tmp_path: Path, git_env: None) -> None:
    notes = migrated_store(cfg, tmp_path)
    init_git(cfg.cloud_project)
    c = hcfg(cfg)
    t = model(three)
    result = review.propose(c, scanner(), t, now=NOW)
    assert result.status == "ok" and result.proposals == 3
    assert result.path == cfg.state_dir / "review" / f"{TODAY}.json"
    md = result.path.with_suffix(".md").read_text(encoding="utf-8")
    assert "## 1. edit: memory/projects/shop/deploy.md" in md and A_NEW in md and A_TEXT in md

    before = git(cfg.cloud_project, "rev-parse", "HEAD").strip()
    c_before = notes["tests"].read_text(encoding="utf-8")
    done = review.apply(c, scanner(), accept=[1, 2], reject=[3], now=NOW)
    assert done.status == "ok", done.message
    assert git(cfg.cloud_project, "rev-list", "--count", f"{before}..HEAD").strip() == "1"
    changed = git(cfg.cloud_project, "diff", "--name-status", before, "HEAD").split("\n")
    assert sorted(filter(None, changed)) == ["D\tprojects/shop/cache.md", "M\tprojects/shop/deploy.md"]
    assert git(cfg.cloud_project, "status", "--porcelain") == ""
    assert "memlane review 2026-12-10" in git(cfg.cloud_project, "log", "-1", "--format=%B")

    meta, body = frontmatter.parse(notes["deploy"].read_text(encoding="utf-8"))
    assert body.strip() == A_NEW and meta["reviewed"] == TODAY and meta["scope"] == "project:shop"
    assert not notes["cache"].exists()
    moved = list((cfg.state_dir / "quarantine").rglob("cache.md"))
    assert len(moved) == 1 and moved[0].read_text(encoding="utf-8").rstrip().endswith(B_TEXT)
    assert notes["tests"].read_text(encoding="utf-8") == c_before

    data = review.load(result.path)
    assert [p["status"] for p in data["proposals"]] == ["applied", "applied", "rejected"]
    # The rejected edit of C is not proposed again; the model sees C, but memlane drops its answer.
    again = review.propose(c, scanner(), model(three), now=NOW + 86400)
    assert again.status == "idle"
    assert again.dropped == {"rejected in the last 90 days": 1}


def test_a_note_edited_since_the_proposal_is_skipped_not_overwritten(
    cfg: Config, tmp_path: Path, git_env: None
) -> None:
    notes = migrated_store(cfg, tmp_path)
    init_git(cfg.cloud_project)
    c = hcfg(cfg)
    review.propose(c, scanner(), model(three), now=NOW)
    owner = notes["deploy"].read_text(encoding="utf-8").replace("1.4", "1.5")
    notes["deploy"].write_text(owner, encoding="utf-8")
    before = git(cfg.cloud_project, "rev-parse", "HEAD")
    done = review.apply(c, scanner(), accept=[1], reject=[], now=NOW)
    assert done.lines == [
        "1 skipped: memory/projects/shop/deploy.md changed since the proposal; "
        "edit it by hand or propose again"
    ]
    assert notes["deploy"].read_text(encoding="utf-8") == owner
    assert git(cfg.cloud_project, "rev-parse", "HEAD") == before
    assert done.commits == []
    assert (
        review.apply(c, scanner(), accept=[1], reject=[], now=NOW).message == "proposal 1 is already skipped"
    )


def test_dry_run_changes_nothing(cfg: Config, tmp_path: Path) -> None:
    notes = migrated_store(cfg, tmp_path)
    c = hcfg(cfg)
    result = review.propose(c, scanner(), model(three), now=NOW)
    assert result.path is not None
    saved = result.path.read_text(encoding="utf-8")
    before = {k: v.read_text(encoding="utf-8") for k, v in notes.items()}
    done = review.apply(c, scanner(), accept=[1, 2], reject=[3], dry_run=True, now=NOW)
    assert done.lines[-1] == "dry run: nothing was changed"
    assert {k: v.read_text(encoding="utf-8") for k, v in notes.items()} == before
    assert result.path.read_text(encoding="utf-8") == saved
    assert not (cfg.state_dir / "quarantine").exists()


def test_without_git_the_changes_are_made_and_not_committed(cfg: Config, tmp_path: Path) -> None:
    migrated_store(cfg, tmp_path)
    c = hcfg(cfg)
    review.propose(c, scanner(), model(three), now=NOW)
    done = review.apply(c, scanner(), accept=[1], reject=[], now=NOW)
    assert done.commits == ["memory: not a git repository, nothing committed"]


def test_apply_refuses_bad_numbers_before_any_change(cfg: Config, tmp_path: Path) -> None:
    notes = migrated_store(cfg, tmp_path)
    c = hcfg(cfg)
    review.propose(c, scanner(), model(three), now=NOW)
    before = notes["deploy"].read_text(encoding="utf-8")
    assert review.apply(c, scanner(), [1, 9], [], now=NOW).message == f"{TODAY} has no proposal 9"
    assert review.apply(c, scanner(), [1], [1], now=NOW).message == "1 is both accepted and rejected"
    assert review.apply(c, scanner(), [], [], now=NOW).status == "error"
    assert review.apply(c, scanner(), [1], [], name="2020-01-01", now=NOW).message == "no review 2020-01-01"
    assert notes["deploy"].read_text(encoding="utf-8") == before
    with pytest.raises(ValueError):
        review.parse_numbers("1,x")


def test_cli_apply_and_show(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migrated_store(cfg, tmp_path)
    review.propose(hcfg(cfg), scanner(), model(three), now=NOW)
    assert cli.main(["review", "show"]) == 0
    assert A_NEW in capsys.readouterr().out
    assert cli.main(["review", "apply", "--accept", "1,x"]) == 2
    assert cli.main(["review", "apply", "--review", TODAY, "--accept", "2", "--dry-run"]) == 0
    assert "2 would be applied: quarantined memory/projects/shop/cache.md" in capsys.readouterr().out


# --- the route and the trust rules -----------------------------------------------------------


def test_a_route_that_is_not_locked_sends_nothing(cfg: Config, tmp_path: Path) -> None:
    migrated_store(cfg, tmp_path)
    unlocked = Response(200, {}, json.dumps({"backend": "local", "locked": False}).encode())
    t = model(three, explain=unlocked)
    result = review.propose(hcfg(cfg), scanner(), t, now=NOW)
    assert result.status == "route"
    assert chats(t) == []
    assert review.reviews(cfg) == []


def test_an_answer_not_from_the_local_backend_is_not_used(cfg: Config, tmp_path: Path) -> None:
    migrated_store(cfg, tmp_path)
    t = harness(chat=Response(200, {"x-harness-backend": "cloud"}, chat_body('{"proposals": []}')))
    assert review.propose(hcfg(cfg), scanner(), t, now=NOW).status == "route"
    assert review.reviews(cfg) == []


def test_a_paid_api_is_refused_before_any_request(cfg: Config, tmp_path: Path) -> None:
    migrated_store(cfg, tmp_path)
    paid = ModelConfig(url="https://api.openai.com/v1", name="gpt-x", trusted_remote=True)
    t = model(three)
    assert review.propose(hcfg(cfg, paid), scanner(), t, now=NOW).status == "refused"
    assert t.calls == []


def test_no_model_configured_is_off(cfg: Config, tmp_path: Path) -> None:
    migrated_store(cfg, tmp_path)
    assert review.propose(cfg, scanner(), model(three), now=NOW).status == "off"


def test_local_facts_go_only_to_the_locked_route(cfg: Config, write_note: Any) -> None:
    write_note(cfg.local_project / "global", "tiny", "Short local thing.")
    write_note(cfg.cloud_project / "global", "stale", A_TEXT, created="2025-01-01", sensitivity="cloud")
    ollama = FakeTransport({"/chat/completions": Response(200, {}, chat_body('{"proposals": []}'))})
    result = review.propose(hcfg(cfg, OLLAMA), scanner(), ollama, now=NOW)
    sent = json.dumps([c[3] for c in chats(ollama)])
    assert "Short local thing" not in sent and A_TEXT in sent
    assert any(k.startswith("local fact kept back") for k in result.dropped)
    t = model(lambda ids: [])
    review.propose(hcfg(cfg), scanner(), t, now=NOW)
    assert "Short local thing" in json.dumps([c[3] for c in chats(t)])
    assert all(c[2].get("x-yllm-memory") == "off" for c in chats(t))


def test_facts_with_a_scan_hit_are_never_sent(cfg: Config, write_note: Any) -> None:
    write_note(
        cfg.cloud_project / "global",
        "leak",
        f"Currently use {SECRET} for 2 hosts.",
        sensitivity="cloud",
        created="2025-01-01",
    )
    t = model(lambda ids: [])
    result = review.propose(hcfg(cfg), scanner(), t, now=NOW)
    assert chats(t) == [] and result.dropped == {"fact with a scan hit kept back": 1}


def test_batches_hold_one_scope_and_at_most_6000_characters(cfg: Config, write_note: Any) -> None:
    for n in range(4):
        body = f"Fact {n} currently says " + "word " * 400
        write_note(cfg.cloud_project / "global", f"g{n}", body, sensitivity="cloud", created="2025-01-01")
    write_note(
        cfg.cloud_project / "projects" / "shop",
        "p",
        "Currently the shop is open.",
        sensitivity="cloud",
        created="2025-01-01",
    )
    t = model(lambda ids: [])
    review.propose(hcfg(cfg), scanner(), t, now=NOW)
    users = [c[3]["messages"][-1]["content"] for c in chats(t)]
    assert len(users) == 3
    assert all(len(u) < review.MAX_BATCH_CHARS + 200 for u in users)
    assert sum('scope="project:shop"' in u for u in users) == 1


# --- what the model may propose --------------------------------------------------------------


def test_bad_proposals_are_dropped(cfg: Config, write_note: Any) -> None:
    g = cfg.cloud_project / "global"
    write_note(g, "a", "Currently alpha runs on port 8080.", sensitivity="cloud", created="2025-01-01")
    write_note(g, "b", "Currently beta runs on port 8081.", sensitivity="cloud", created="2025-01-01")

    def answer(ids: dict[str, str]) -> list[dict[str, Any]]:
        a, b = sorted(ids.values())
        return [
            {"action": "edit", "ids": ["f9"], "new_text": "x"},
            {"action": "edit", "ids": [a], "new_text": f"Use {SECRET} now."},
            {"action": "merge", "ids": [a], "new_text": "one"},
            {"action": "keep", "ids": [b]},
            {"action": "delete", "ids": [a], "why": "old"},
            {"action": "edit", "ids": [a], "new_text": "again"},
        ]

    result = review.propose(hcfg(cfg), scanner(), model(answer), now=NOW)
    assert result.proposals == 1
    assert result.dropped == {
        "proposal dropped: unknown ids": 1,
        "proposal dropped: scan hit in the new text": 1,
        "proposal dropped: merge with 1 id(s)": 1,
        "proposal dropped: a fact already in another proposal": 1,
    }


def test_a_bad_answer_drops_its_batch_only(cfg: Config, write_note: Any) -> None:
    write_note(
        cfg.cloud_project / "global",
        "a",
        "Currently alpha runs on port 8080.",
        sensitivity="cloud",
        created="2025-01-01",
    )
    t = harness(chat=Response(200, {"x-harness-backend": "local"}, chat_body("not json")))
    result = review.propose(hcfg(cfg), scanner(), t, now=NOW)
    assert result.status == "idle" and result.dropped == {"batch with a bad answer": 1}


def _fact(scope: str, text: str) -> review.Fact:
    return review.Fact("memory/x.md", Path("x.md"), "memory", scope, False, text, "0", {}, 0.0)


@pytest.mark.parametrize(
    ("scope", "text", "target", "refusal"),
    [
        ("project:shop", "The shop builds with make.", "global", None),
        ("unscoped", "The cafe opens at nine.", "project:cafe", None),
        ("global", "The cafe opens at nine.", "project:cafe", None),
        ("global", "Answers stay short.", "project:cafe", "its text does not name cafe"),
        (
            "project:shop",
            "The shop and the cafe share a build.",
            "project:cafe",
            "it belongs to project shop",
        ),
        ("global", "The cafe opens.", "project:../x", "not a scope"),
        ("global", "The cafe opens.", "global", "the same scope"),
        ("unscoped", "The ui stays quiet.", "project:ui", "its text does not name ui"),
    ],
)
def test_rescope_keeps_the_own_project_rule(scope: str, text: str, target: str, refusal: str | None) -> None:
    assert review.rescope_refusal(_fact(scope, text), target) == refusal


def test_an_accepted_rescope_moves_the_note(cfg: Config, write_note: Any, git_env: None) -> None:
    write_note(
        cfg.cloud_project / "inbox" / "unscoped", "loose", "The cafe opens at nine.", sensitivity="cloud"
    )
    init_git(cfg.cloud_project)

    def answer(ids: dict[str, str]) -> list[dict[str, Any]]:
        return [{"action": "rescope", "ids": list(ids.values()), "scope": "project:cafe", "why": "names it"}]

    review.propose(hcfg(cfg), scanner(), model(answer), now=NOW)
    done = review.apply(hcfg(cfg), scanner(), [1], [], now=NOW)
    assert done.lines == ["1 applied: moved memory/inbox/unscoped/loose.md to memory/projects/cafe/loose.md"]
    meta, _ = frontmatter.parse(
        (cfg.cloud_project / "projects" / "cafe" / "loose.md").read_text(encoding="utf-8")
    )
    assert meta["scope"] == "project:cafe" and meta["sensitivity"] == "cloud" and meta["reviewed"] == TODAY
    assert git(cfg.cloud_project, "status", "--porcelain") == ""
    shown = git(cfg.cloud_project, "show", "--no-renames", "--name-status", "--format=", "HEAD").split()
    assert shown == ["D", "inbox/unscoped/loose.md", "A", "projects/cafe/loose.md"]


def test_merge_keeps_the_first_note_and_quarantines_the_rest(cfg: Config, write_note: Any) -> None:
    g = cfg.cloud_project / "global"
    one = write_note(g, "one", "Currently alpha runs on port 8080.", sensitivity="cloud")
    two = write_note(g, "two", "Currently alpha listens on port 8080.", sensitivity="cloud")

    def answer(ids: dict[str, str]) -> list[dict[str, Any]]:
        return [{"action": "merge", "ids": sorted(ids.values()), "new_text": "Alpha listens on port 8080."}]

    review.propose(hcfg(cfg), scanner(), model(answer), now=NOW)
    assert review.apply(hcfg(cfg), scanner(), [1], [], now=NOW).status == "ok"
    assert frontmatter.parse(one.read_text(encoding="utf-8"))[1].strip() == "Alpha listens on port 8080."
    assert not two.exists()


# --- the observer's queue --------------------------------------------------------------------


def queue_row(
    text: str, scope: str = "project:shop", sensitivity: str = "cloud", **extra: Any
) -> dict[str, Any]:
    project = "memory" if sensitivity == "cloud" else "memory-local"
    row = {
        "id": f"q{abs(hash(text)) % 10**8}",
        "kind": "add",
        "text": text,
        "scope": scope,
        "sensitivity": sensitivity,
        "project": project,
        "source": "observer:abcd1234",
        "session_note": "history/shop/2026-12-09-abcd1234",
        "proposed_at": "2026-12-09T10:00:00Z",
    }
    return {**row, **extra}


def test_queued_adds_are_proposed_without_a_model_and_consumed(cfg: Config, git_env: None) -> None:
    init_git(cfg.cloud_project)
    rows = [
        queue_row("The shop deploys from the release branch."),
        queue_row("Private detail kept on this machine only.", scope="global", sensitivity="local"),
        queue_row("A row with a bad scope.", scope="project:../up"),
        queue_row(f"Leaky {SECRET}"),
        queue_row("Claims cloud but sits in the local project.", project="memory-local"),
    ]
    observe._append_jsonl(observe.queue_file(cfg), rows)
    t = model(lambda ids: [])
    result = review.propose(hcfg(cfg), scanner(), t, now=NOW)
    assert chats(t) == []  # nothing in the store is a candidate; adds need no model
    assert result.proposals == 2
    assert result.dropped == {"queue rows ignored (malformed or a scan hit)": 3}
    data = review.load(result.path) if result.path else {}
    assert [(p["action"], p["project"], p["scope"]) for p in data["proposals"]] == [
        ("add", "memory", "project:shop"),
        ("add", "memory-local", "global"),
    ]

    done = review.apply(hcfg(cfg), scanner(), accept=[1], reject=[2], now=NOW)
    assert done.lines[0] == "1 applied: added memory/projects/shop/the-shop-deploys-from-the-release.md"
    note = cfg.cloud_project / "projects" / "shop" / "the-shop-deploys-from-the-release.md"
    meta, body = frontmatter.parse(note.read_text(encoding="utf-8"))
    assert body.strip() == rows[0]["text"]
    assert (meta["scope"], meta["sensitivity"], meta["source"], meta["reviewed"]) == (
        "project:shop",
        "cloud",
        "observer:abcd1234",
        TODAY,
    )
    assert not list((cfg.local_project / "global").glob("*.md"))
    left = {r["id"] for r in observe.read_jsonl(observe.queue_file(cfg))}
    assert left == {r["id"] for r in rows[2:]}
    assert done.commits[0].startswith("memory: committed ")


def test_an_accepted_add_is_not_proposed_again_even_if_the_queue_was_not_trimmed(cfg: Config) -> None:
    observe._append_jsonl(observe.queue_file(cfg), [queue_row("The shop deploys from the release branch.")])
    review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW)
    with observe.run_lock(cfg) as held:  # the observer is running: the queue stays as it is
        assert held
        done = review.apply(hcfg(cfg), scanner(), [1], [], now=NOW)
    assert "the observer is running" in done.lines[-1]
    assert len(observe.read_jsonl(observe.queue_file(cfg))) == 1
    assert review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW).status == "idle"


def test_rejections_expire_after_90_days(cfg: Config) -> None:
    observe._append_jsonl(observe.queue_file(cfg), [queue_row("The shop deploys from the release branch.")])
    review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW)
    review.apply(hcfg(cfg), scanner(), [], [1], now=NOW)
    observe._append_jsonl(observe.queue_file(cfg), [queue_row("The shop deploys from the release branch.")])
    assert review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW + 89 * 86400).status == "idle"
    later = review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW + 91 * 86400)
    assert later.status == "ok" and later.proposals == 1


# --- show, files, doctor ---------------------------------------------------------------------


def test_show_hides_local_text_unless_asked(cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
    observe._append_jsonl(
        observe.queue_file(cfg), [queue_row("Private detail kept on this machine only.", "global", "local")]
    )
    result = review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW)
    assert result.path is not None
    assert "Private detail" in result.path.with_suffix(".md").read_text(encoding="utf-8")
    assert cli.main(["review", "show"]) == 0
    out = capsys.readouterr().out
    assert "Private detail" not in out and review.HIDDEN in out
    assert cli.main(["review", "show", "--include-local"]) == 0
    assert "Private detail" in capsys.readouterr().out


def test_review_files_are_private_and_numbered(cfg: Config) -> None:
    for text in ("First made-up fact for the shop.", "Second made-up fact for the shop."):
        observe._append_jsonl(observe.queue_file(cfg), [queue_row(text)])
        review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW)
    names = [p.name for p in review.reviews(cfg)]
    assert names == [f"{TODAY}.json", f"{TODAY}-2.json"]
    for path in review.reviews(cfg):
        assert path.stat().st_mode & 0o077 == 0
    assert review.find_review(cfg, None) == review.reviews(cfg)[-1]
    assert review.last_review(cfg) == (f"{TODAY}-2", 2)  # the first row is still queued


def test_a_second_review_command_waits_for_the_first(cfg: Config) -> None:
    with observe.run_lock(cfg, review.review_dir(cfg)) as held:
        assert held
        assert review.propose(hcfg(cfg), scanner(), model(lambda ids: []), now=NOW).status == "busy"
        assert review.apply(hcfg(cfg), scanner(), [1], [], now=NOW).status == "busy"
