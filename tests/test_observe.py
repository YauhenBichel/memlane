"""The observer: markers, caps, history notes, proposals, failures. All data is made up.

Sessions are fake context-handoff folders under tmp_path; the model is a fake transport. No test
reads a real session or calls a real model.
"""

from __future__ import annotations

import dataclasses
import json
import os
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from test_model import LOCKED, FakeTransport, chat_body, models

from memlane import bm, cli, config, doctor, init, observe, store
from memlane.config import Config, ModelConfig
from memlane.model import Response
from memlane.scan import Scanner

NOW = 1_800_000_000.0  # a fixed clock
DAY = 86400.0

ANSWER = {
    "goal": "Add a retry budget to the made-up widget service.",
    "done": ["Wrote the budget class", "Added tests"],
    "decisions": ["Keep the budget per host, not global"],
    "open": ["Document the new setting"],
    "relates_to": ["example/widgets#12", "widgets", "not a [[link]] name"],
    "facts": [
        {
            "text": "The widget service reads its budget from WIDGET_BUDGET.",
            "scope": "project",
            "sensitivity": "cloud",
        },
        {"text": "The user prefers small pull requests.", "scope": "global"},
    ],
}


def scanner() -> Scanner:
    return Scanner((), use_detect_secrets=False)


def ollama(answer: Any = None, status: int = 200) -> FakeTransport:
    content = json.dumps(ANSWER if answer is None else answer) if not isinstance(answer, str) else answer
    return FakeTransport({"/v1/chat/completions": Response(status, {}, chat_body(content))})


@pytest.fixture
def ocfg(cfg: Config, tmp_path: Path) -> Config:
    """A config with context-handoff present and an Ollama-style model on loopback."""
    assert cfg.observe.handoff_dir is not None
    cfg.observe.handoff_dir.mkdir(parents=True)
    return dataclasses.replace(cfg, model=ModelConfig(url="http://127.0.0.1:11434/v1", name="tiny-model:1b"))


def repo(tmp_path: Path, name: str) -> Path:
    root = tmp_path / "code" / name
    (root / ".git").mkdir(parents=True)
    return root


def session(cfg: Config, sid: str, note: str = "Worked on the made-up widget service.", **files: str) -> Path:
    assert cfg.observe.handoff_dir is not None
    folder = cfg.observe.handoff_dir / observe.session_dirname(sid)
    folder.mkdir(parents=True, exist_ok=True)
    if note:
        (folder / "note.md").write_text(f"# Session note\n\n{note}\n", encoding="utf-8")
    for name, text in files.items():
        (folder / f"{name.replace('_', '-')}.md").write_text(text, encoding="utf-8")
    return folder


def run(cfg: Config, transport: FakeTransport, now: float = NOW, **kw: Any) -> observe.RunResult:
    return observe.run_pending(cfg, scanner(), transport, runner=lambda a, e: bm.Result(0, ""), now=now, **kw)


# --- markers -----------------------------------------------------------------------------------


def test_mark_writes_a_private_marker(ocfg: Config, tmp_path: Path) -> None:
    path = observe.mark(ocfg, "sess-aaaa1111", str(tmp_path), now=NOW)
    assert path is not None and path.name == "sess-aaaa1111.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    (marker,) = observe.markers(ocfg)
    assert (marker.session, marker.agent, marker.marked_at) == ("sess-aaaa1111", "claude-code", NOW)


def test_mark_hashes_an_unsafe_session_id(ocfg: Config) -> None:
    path = observe.mark(ocfg, "../../etc/passwd", "/", now=NOW)
    assert path is not None and path.parent == observe.pending_dir(ocfg)
    assert path.name.startswith("h-") and len(path.stem) == 34


def test_mark_does_nothing_without_context_handoff_or_session(cfg: Config) -> None:
    assert observe.mark(cfg, "sess-1", "/") is None  # no handoff folder in this config
    assert observe.markers(cfg) == []


def test_markers_are_capped_by_age_and_count(ocfg: Config) -> None:
    small = dataclasses.replace(
        ocfg, observe=dataclasses.replace(ocfg.observe, max_markers=3, max_age_days=30)
    )
    observe.mark(small, "old-one", "/", now=NOW - 31 * DAY)
    for i in range(5):
        observe.mark(small, f"sess-{i}", "/", now=NOW + i)
    left = [m.session for m in observe.markers(small)]
    assert left == ["sess-2", "sess-3", "sess-4"]
    assert observe.load_status(small)["dropped"] == 3


def test_a_broken_marker_is_removed(ocfg: Config) -> None:
    folder = observe.pending_dir(ocfg)
    folder.mkdir(parents=True)
    (folder / "junk.json").write_text("{not json")
    assert observe.markers(ocfg) == []
    assert not (folder / "junk.json").exists()


# --- a run -------------------------------------------------------------------------------------


def test_three_sessions_give_three_history_notes(ocfg: Config, tmp_path: Path) -> None:
    root = repo(tmp_path, "widgets")
    for i in range(4):
        session(ocfg, f"sess-{i}000aaaa")
        observe.mark(ocfg, f"sess-{i}000aaaa", str(root / "src"), now=NOW + i)
    result = run(ocfg, ollama())
    assert result.status == "ok"
    assert [p.name[-11:] for p in result.written] == ["sess0000.md", "sess1000.md", "sess2000.md"]
    assert len(result.written) == 3 and result.pending == 1  # at most 3 per run, oldest first
    assert [m.session for m in observe.markers(ocfg)] == ["sess-3000aaaa"]
    for path in result.written:
        assert path.parent == ocfg.cloud_project / "history" / "widgets"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_history_note(ocfg: Config, tmp_path: Path) -> None:
    root = repo(tmp_path, "widgets")
    session(ocfg, "sess-1234abcd")
    observe.mark(ocfg, "sess-1234abcd", str(root), now=NOW)
    (path,) = run(ocfg, ollama()).written
    note = store.read_note(path)
    assert note is not None
    assert note.type == "session" and note.sensitivity == "cloud" and note.scope == "project:widgets"
    assert note.meta["permalink"] == f"history/widgets/{path.stem}"
    assert note.meta["source"] == "observer:sess1234"
    assert note.title.startswith("Session ") and "(widgets)" in note.title
    body = note.text
    for heading in ("## Goal", "## Done", "## Decisions", "## Open", "## Relations"):
        assert heading in body
    assert "- [decision] Keep the budget per host, not global" in body
    assert "- [open] Document the new setting" in body
    assert "- relates_to [[example/widgets#12]]" in body and "- relates_to [[widgets]]" in body
    assert "[[link]]" not in body  # an unsafe relation is dropped


def test_history_notes_are_never_briefed(ocfg: Config, tmp_path: Path) -> None:
    from memlane import brief

    root = repo(tmp_path, "widgets")
    session(ocfg, "sess-1234abcd")
    observe.mark(ocfg, "sess-1234abcd", str(root), now=NOW)
    run(ocfg, ollama())
    result = brief.build(ocfg, root, scanner())
    assert "retry budget" not in result.context


def test_a_local_session_writes_to_memory_local_and_its_facts_stay_local(
    ocfg: Config, tmp_path: Path
) -> None:
    session(ocfg, "sess-local01")
    observe.mark(ocfg, "sess-local01", str(tmp_path / "nowhere"), agent="local", now=NOW)
    (path,) = run(ocfg, ollama()).written
    assert path.parent == ocfg.local_project / "history" / "global"
    note = store.read_note(path)
    assert note is not None and note.sensitivity == "local" and note.scope == ""
    rows = observe.read_jsonl(observe.queue_file(ocfg))
    assert rows and all(r["sensitivity"] == "local" and r["project"] == "memory-local" for r in rows)


def test_facts_go_to_the_review_queue_not_the_store(ocfg: Config, tmp_path: Path) -> None:
    root = repo(tmp_path, "widgets")
    session(ocfg, "sess-1234abcd")
    observe.mark(ocfg, "sess-1234abcd", str(root), now=NOW)
    result = run(ocfg, ollama())
    assert result.proposed == 2
    rows = observe.read_jsonl(observe.queue_file(ocfg))
    assert [(r["kind"], r["scope"], r["sensitivity"]) for r in rows] == [
        ("add", "project:widgets", "cloud"),
        ("add", "global", "local"),  # no sensitivity given means local
    ]
    assert all(r["source"] == "observer:sess1234" for r in rows)
    assert stat.S_IMODE(observe.queue_file(ocfg).stat().st_mode) == 0o600
    facts = [n for n in store.notes_in(ocfg.cloud_project) if n.type != "session"]
    assert facts == []


def test_the_input_is_the_newest_summary_and_the_note_never_the_transcript(ocfg: Config) -> None:
    folder = session(ocfg, "sess-in", note="note words", summary_1="old summary", summary_2="new summary")
    (folder / "transcript.jsonl").write_text("transcript words")
    (folder / "prompts.jsonl").write_text("prompt words")
    observe.mark(ocfg, "sess-in", "/", now=NOW)
    transport = ollama()
    run(ocfg, transport)
    sent = json.dumps(transport.calls[0][3])
    assert "new summary" in sent and "note words" in sent
    assert "old summary" not in sent and "transcript words" not in sent and "prompt words" not in sent


def test_a_session_already_written_is_not_sent_again(ocfg: Config) -> None:
    session(ocfg, "sess-1234abcd")
    observe.mark(ocfg, "sess-1234abcd", "/", now=NOW)
    run(ocfg, ollama())
    observe.mark(ocfg, "sess-1234abcd", "/", now=NOW)
    transport = ollama()
    result = run(ocfg, transport)
    assert transport.calls == [] and result.written == [] and observe.markers(ocfg) == []


# --- failures ----------------------------------------------------------------------------------


def test_no_model_keeps_markers_capped_and_nothing_errors(cfg: Config, tmp_path: Path) -> None:
    assert cfg.observe.handoff_dir is not None
    cfg.observe.handoff_dir.mkdir(parents=True)
    small = dataclasses.replace(cfg, observe=dataclasses.replace(cfg.observe, max_markers=2))
    for i in range(4):
        session(small, f"sess-{i}")
        observe.mark(small, f"sess-{i}", "/", now=NOW + i)
    result = run(small, FakeTransport({}))
    assert result.status == "off" and "init --model" in result.message
    assert [m.session for m in observe.markers(small)] == ["sess-2", "sess-3"]


def test_unreachable_model_stops_at_once_and_markers_stay(ocfg: Config) -> None:
    for i in range(3):
        session(ocfg, f"sess-{i}")
        observe.mark(ocfg, f"sess-{i}", "/", now=NOW + i)
    transport = FakeTransport({})  # every request: connection refused
    result = run(ocfg, transport)
    assert result.status == "offline" and len(transport.calls) == 1
    assert len(observe.markers(ocfg)) == 3
    status = observe.load_status(ocfg)
    assert status["unreachable_since"] == observe._iso(NOW)
    run(ocfg, transport, now=NOW + DAY)
    assert observe.load_status(ocfg)["unreachable_since"] == observe._iso(NOW)  # the first time it failed


def test_a_paid_url_sends_nothing_and_keeps_the_markers(ocfg: Config) -> None:
    paid = dataclasses.replace(ocfg, model=ModelConfig(url="https://api.openai.com/v1", name="m"))
    session(paid, "sess-1")
    observe.mark(paid, "sess-1", "/", now=NOW)
    transport = ollama()
    result = run(paid, transport)
    assert result.status == "refused" and transport.calls == []
    assert len(observe.markers(paid)) == 1


def test_harness_route_not_locked_sends_no_session_text(ocfg: Config) -> None:
    hcfg = dataclasses.replace(ocfg, model=ModelConfig(profile="llm-harness", url="http://127.0.0.1:11500"))
    session(hcfg, "sess-1", note="made-up private words")
    observe.mark(hcfg, "sess-1", "/", now=NOW)
    explain = Response(200, {}, json.dumps({**LOCKED, "locked": False}).encode())
    transport = FakeTransport({"/route/explain": explain, "/v1/chat/completions": Response(200, {}, b"")})
    result = run(hcfg, transport)
    assert result.status == "route"
    assert [c[1].rsplit("/", 1)[-1] for c in transport.calls] == ["explain"]
    assert "private words" not in json.dumps(transport.calls)
    assert len(observe.markers(hcfg)) == 1


def test_harness_profile_end_to_end(ocfg: Config) -> None:
    hcfg = dataclasses.replace(
        ocfg, model=ModelConfig(profile="llm-harness", url="http://127.0.0.1:11500/v1")
    )
    for i in range(3):
        session(hcfg, f"sess-{i}")
        observe.mark(hcfg, f"sess-{i}", "/", now=NOW + i)
    transport = FakeTransport(
        {
            "/route/explain": Response(200, {}, json.dumps(LOCKED).encode()),
            "/v1/chat/completions": Response(
                200, {"x-harness-backend": "local"}, chat_body(json.dumps(ANSWER))
            ),
        }
    )
    result = run(hcfg, transport)
    assert result.status == "ok" and len(result.written) == 3
    assert all(c[2]["x-harness-client"] == "memlane" for c in transport.calls)


@pytest.mark.parametrize(
    "answer",
    [
        "Sure! Here is the summary: the session went well.",
        json.dumps({**ANSWER, "goal": "x" * 2990}),
        json.dumps({"goal": "no lists"}),
        json.dumps({**ANSWER, "done": "not a list"}),
        json.dumps(["a", "list"]),
    ],
)
def test_a_bad_answer_is_skipped_and_nothing_is_written(ocfg: Config, answer: str) -> None:
    session(ocfg, "sess-1")
    observe.mark(ocfg, "sess-1", "/", now=NOW)
    result = run(ocfg, ollama(answer))
    assert result.written == [] and result.skipped == 1
    assert observe.read_jsonl(observe.skipped_file(ocfg))[0]["reason"] == "bad-answer"
    assert observe.markers(ocfg) == []


def test_answers_in_a_fence_or_after_thinking_are_accepted() -> None:
    body = json.dumps(ANSWER)
    assert observe.parse_answer(f"```json\n{body}\n```")["goal"] == ANSWER["goal"]
    assert observe.parse_answer(f"<think>hmm</think>\n{body}")["goal"] == ANSWER["goal"]


def test_over_3000_characters_is_rejected() -> None:
    long = json.dumps({**ANSWER, "relates_to": ["r" * 90] * 10, "open": ["o" * 280] * 8})
    assert len(long) > 3000
    with pytest.raises(observe.ModelError, match="limit is 3000"):
        observe.parse_answer(long)


def test_a_scan_hit_in_the_input_skips_the_session_without_sending(ocfg: Config) -> None:
    key = "AKIA" + "Z" * 16  # privacy-guard: allow - a made-up key shape
    session(ocfg, "sess-1", note=f"deploy key {key}")
    observe.mark(ocfg, "sess-1", "/", now=NOW)
    transport = ollama()
    result = run(ocfg, transport)
    assert transport.calls == [] and result.skipped == 1
    (row,) = observe.read_jsonl(observe.skipped_file(ocfg))
    assert row["reason"] == "scan-input" and row["rules"]
    assert key not in observe.skipped_file(ocfg).read_text()


def test_a_scan_hit_in_the_answer_writes_nothing(ocfg: Config) -> None:
    session(ocfg, "sess-1")
    observe.mark(ocfg, "sess-1", "/", now=NOW)
    key = "AKIA" + "Q" * 16  # privacy-guard: allow - a made-up key shape
    leaked = {**ANSWER, "done": [f"set the key {key}"]}
    result = run(ocfg, ollama(leaked))
    assert result.written == []
    assert observe.read_jsonl(observe.skipped_file(ocfg))[0]["reason"] == "scan-output"


def test_a_session_with_no_notes_is_skipped(ocfg: Config) -> None:
    observe.mark(ocfg, "sess-empty", "/", now=NOW)
    transport = ollama()
    result = run(ocfg, transport)
    assert transport.calls == [] and result.skipped == 1 and observe.markers(ocfg) == []


def test_a_second_run_exits_while_one_holds_the_lock(ocfg: Config) -> None:
    with observe.run_lock(ocfg) as held:
        assert held
        assert run(ocfg, ollama()).status == "busy"


def test_history_writes_reindex_each_changed_project_once(ocfg: Config, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    exe = tmp_path / "bin" / "bm"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    bcfg = dataclasses.replace(ocfg, bm_path=str(exe))
    folder = bm.config_dir_for(bcfg, "memory")
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"projects": {"memory": str(bcfg.cloud_project)}}))
    for i in range(2):
        session(bcfg, f"sess-{i}")
        observe.mark(bcfg, f"sess-{i}", "/", now=NOW + i)
    observe.run_pending(
        bcfg, scanner(), ollama(), runner=lambda a, e: calls.append(a) or bm.Result(0, ""), now=NOW
    )
    assert [c[1:] for c in calls] == [["project", "index", "memory"]]


# --- doctor, cli, init -------------------------------------------------------------------------


def lines_of(cfg: Config) -> str:
    out: list[str] = []
    doctor.check_observe(cfg, doctor.Report(out.append))
    return "\n".join(out)


def test_doctor_says_why_observe_is_off(cfg: Config) -> None:
    text = lines_of(cfg)
    assert "off: context-handoff not found" in text and "off: no [model]" in text


def test_doctor_lists_pending_dropped_skipped_and_refusals(ocfg: Config) -> None:
    key = "AKIA" + "Z" * 16  # privacy-guard: allow - a made-up key shape
    session(ocfg, "sess-hit", note=f"key {key}")
    observe.mark(ocfg, "sess-hit", "/", now=NOW)
    observe.mark(ocfg, "sess-old", "/", now=NOW - 40 * DAY)
    run(ocfg, ollama())
    session(ocfg, "sess-wait")
    observe.mark(ocfg, "sess-wait", "/", now=NOW)
    run(ocfg, FakeTransport({}))
    text = lines_of(ocfg)
    assert "ok    model tiny-model:1b" in text
    assert "1 session(s) pending; model unreachable since" in text
    assert "1 pending session(s) dropped" in text
    assert "session sesshit: scan-input" in text
    assert key not in text
    paid = dataclasses.replace(ocfg, model=ModelConfig(url="https://api.anthropic.com", name="m"))
    assert "FAIL  model refused: api.anthropic.com is a paid API" in lines_of(paid)


def test_cli_mark_hook_reads_the_hook_input(
    ocfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(config, "load", lambda env=None: ocfg)
    monkeypatch.setattr(cli, "_hook_input", lambda: {"session_id": "sess-hook01", "cwd": "/"})
    assert cli.main(["observe", "--mark", "--hook"]) == 0
    assert json.loads(capsys.readouterr().out) == {"suppressOutput": True}
    assert [m.session for m in observe.markers(ocfg)] == ["sess-hook01"]


def test_cli_hook_never_fails(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    def boom(env: Mapping[str, str] | None = None) -> Config:
        raise config.ConfigError("broken config")

    monkeypatch.setattr(config, "load", boom)
    monkeypatch.setattr(cli, "_hook_input", lambda: {})
    for argv in (["observe", "--mark", "--hook"], ["observe", "--pending", "--detach", "--hook"]):
        assert cli.main(argv) == 0
        assert json.loads(capsys.readouterr().out) == {"suppressOutput": True}


def test_cli_detach_starts_one_background_run(ocfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[dict[str, Any]] = []

    class FakePopen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            started.append({"argv": argv, **kw})

    monkeypatch.setattr(config, "load", lambda env=None: ocfg)
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(cli, "_hook_input", lambda: {})
    assert cli.main(["observe", "--pending", "--detach", "--hook"]) == 0
    assert started == []  # nothing pending: nothing started
    observe.mark(ocfg, "sess-1", "/", now=NOW)
    assert cli.main(["observe", "--pending", "--detach", "--hook"]) == 0
    (call,) = started
    assert call["argv"][1:] == ["-m", "memlane", "observe", "--pending"]
    assert call["start_new_session"] is True
    log = observe.observe_dir(ocfg) / "last-run.log"
    assert stat.S_IMODE(log.stat().st_mode) == 0o600


def test_observe_needs_mark_or_pending() -> None:
    with pytest.raises(SystemExit):
        cli.main(["observe"])


def test_init_model_writes_the_chosen_model(cfg: Config) -> None:
    init.write_config(cfg, cfg.store)
    transport = FakeTransport(
        {
            "127.0.0.1:11434/v1/models": models("tiny-model:1b", "other-model:3b"),
            "127.0.0.1:11500/v1/models": models("llm-harness/local-only"),
        }
    )
    picked: list[list[str]] = []

    def pick(question: str, options: list[str]) -> int | None:
        picked.append(options)
        return 1

    assert init.choose_model(cfg, pick, transport) == 0
    assert len(picked[0]) == 3 and "locked local route" in picked[0][2]
    loaded = config.load()
    assert loaded.model == ModelConfig(
        profile="openai", url="http://127.0.0.1:11434/v1", name="other-model:3b", timeout_s=30.0
    )
    assert init.choose_model(cfg, lambda q, o: 0, transport) == 0  # already set: left alone
    assert config.load().model.name == "other-model:3b"


def test_init_model_harness_choice(cfg: Config) -> None:
    init.write_config(cfg, cfg.store)
    transport = FakeTransport({"127.0.0.1:11500/v1/models": models("llm-harness/local-only")})
    assert init.choose_model(cfg, lambda q, o: 0, transport) == 0
    loaded = config.load().model
    assert (loaded.profile, loaded.url, loaded.name, loaded.configured) == (
        "llm-harness",
        "http://127.0.0.1:11500/v1",
        "",
        True,
    )


def test_init_model_without_a_choice_or_server_writes_nothing(cfg: Config) -> None:
    init.write_config(cfg, cfg.store)
    before = cfg.config_file.read_text()
    assert init.choose_model(cfg, lambda q, o: None, FakeTransport({})) == 0
    transport = FakeTransport({"127.0.0.1:1234/v1/models": models("tiny-model:1b")})
    assert init.choose_model(cfg, lambda q, o: None, transport) == 0
    assert cfg.config_file.read_text() == before


def test_model_config_validation(env: dict[str, str]) -> None:
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True)
    for bad in ('profile = "cloud"', "trusted_remote = 1", "timeout_s = 0", 'timeout_s = "30"'):
        (cdir / "config.toml").write_text(f"[model]\n{bad}\n")
        with pytest.raises(config.ConfigError):
            config.load(env)
    (cdir / "config.toml").write_text('[model]\nurl = "http://127.0.0.1:1/v1"\nname = "a"\n')
    over = config.load({**env, "MEMLANE_MODEL_URL": "http://127.0.0.1:2/v1", "MEMLANE_MODEL": "b"})
    assert (over.model.url, over.model.name) == ("http://127.0.0.1:2/v1", "b")


def test_the_default_config_still_parses_and_has_no_model(env: dict[str, str]) -> None:
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True)
    (cdir / "config.toml").write_text(config.render_default(Path("/tmp/x")))
    loaded = config.load(env)
    assert not loaded.model.configured and loaded.observe.max_per_run == 3


def test_schema_file_and_prompt_ship_with_the_package() -> None:
    spec = observe.schema()
    assert spec["required"] == ["goal", "done", "decisions", "open"]
    assert "JSON" in observe.prompt()
    assert observe.validate(ANSWER, spec) == []


def test_no_basic_memory_import_anywhere() -> None:
    src = Path(observe.__file__).parent
    for path in src.rglob("*.py"):
        text = path.read_text()
        assert "import basic_memory" not in text and "from basic_memory" not in text, path


def test_markers_survive_a_restart_with_mode_0600(ocfg: Config) -> None:
    observe.mark(ocfg, "sess-1", "/", now=NOW)
    for path in observe.pending_dir(ocfg).iterdir():
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
