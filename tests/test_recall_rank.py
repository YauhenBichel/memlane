"""Ranked, compact cloud tiers (1.2.0): what fits in llm-harness's per-tier budget is the most useful.

llm-harness keeps whole facts from the front of each tier until the next would pass
HARNESS_MEMORY_TIER_CHARS (2,000 by default). Each cloud fact is one line of at most
`[recall] line_chars` (200) characters, so at least ten fit. Every fact here is made up.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from memlane import config, recall, scan, stats, store
from memlane.config import Config, RecallConfig
from memlane.store import Note

FIXTURES = Path(__file__).parent / "fixtures" / "recall"
NOW = 1_800_000_000.0
SECRET_LINE = "DB_" + "PASSWORD=" + "hunter2" + "correcthorse"  # built at run time; made up
WORDS = "alpha bravo cargo delta engine falcon garden harbor island jungle kettle lemon".split()


def _rng(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311 - made-up test data, not a secret


def _note(body: str, title: str = "", name: str = "fact", **meta: Any) -> Note:
    if title:
        meta["title"] = title
    return Note(path=Path(f"/store/memory/global/{name}.md"), meta=meta, body=body, mtime=NOW)


def _prose(rng: random.Random, chars: int) -> str:
    """Sentences of made-up words, about `chars` long."""
    out: list[str] = []
    size = 0
    while size < chars:
        sentence = " ".join(rng.choice(WORDS) for _ in range(rng.randint(8, 20))).capitalize() + "."
        out.append(sentence)
        size += len(sentence) + 1
    return " ".join(out)


def _texts(data: dict[str, Any], tier: str) -> list[str]:
    return [f["text"] for f in data["tiers"][tier]]


def _ids(data: dict[str, Any], tier: str) -> list[str]:
    return [f["id"] for f in data["tiers"][tier]]


# --- the compact line --------------------------------------------------------------------------


def test_a_short_fact_is_title_and_first_sentence_with_its_note_name() -> None:
    note = _note("Answer in short sentences. Avoid jargon.\n\nWhy: the reader is busy.", "Style", "style")
    assert recall.compact_text(note) == "Style: Answer in short sentences. (note: style)"


def test_the_description_wins_over_the_body() -> None:
    note = _note("A long body.", "Units", "units", description="Use  metric\n units everywhere")
    assert recall.compact_text(note) == "Units: Use metric units everywhere (note: units)"


def test_headings_and_a_repeated_title_are_skipped() -> None:
    note = _note("# Units\n\n- Use metric units. Always.", "Units", "units")
    assert recall.compact_text(note) == "Units: Use metric units. (note: units)"
    assert recall.compact_text(_note("Units", "Units", "units")) == "Units (note: units)"
    assert recall.compact_text(_note("Units are metric.", "Units", "u")) == "Units are metric. (note: u)"


@pytest.mark.parametrize("limit", [80, 160, 200, 400])
def test_a_long_fact_is_cut_to_the_limit_on_a_word(limit: int) -> None:
    rng = _rng(limit)
    note = _note(" ".join(rng.choice(WORDS) for _ in range(600)), "A long fact", "long-fact")
    line = recall.compact_text(note, limit)
    assert recall.harness_len(line) <= limit
    assert line.endswith("… (note: long-fact)")
    head = line.removesuffix("… (note: long-fact)").removeprefix("A long fact: ")
    assert all(w in WORDS for w in head.split())  # ends on a whole word
    assert "\n" not in line


def test_the_limit_counts_like_llm_harness() -> None:
    note = _note("\U0001f600" * 500, "Emoji", "emoji")  # each one is two UTF-16 units
    line = recall.compact_text(note, 100)
    assert recall.harness_len(line) <= 100 < len(line) * 2


def test_a_very_long_note_name_is_cut() -> None:
    note = _note("Short.", "T", "n" * 200)
    line = recall.compact_text(note, 100)
    assert recall.harness_len(line) <= 100 and line.startswith("T: ")


def test_the_line_is_deterministic() -> None:
    note = _note(_prose(_rng(1), 1500), "Same", "same")
    assert len({recall.compact_text(note) for _ in range(5)}) == 1


# --- ranking -----------------------------------------------------------------------------------


def _fact(
    id_: str, *, pin: bool = False, project: bool = False, day: int = 0, text: str = "x"
) -> recall.Fact:
    meta: dict[str, Any] = {"pin": True} if pin else {}
    note = Note(path=Path(id_), meta=meta, body=text, mtime=NOW + day * recall.DAY)
    return recall.Fact(id=id_, text=text, local=False, reviewed=False, note=note, project=project, line=text)


def test_rank_key_order() -> None:
    facts = [
        _fact("h-id-b", text="same"),
        _fact("g-id-a", text="same"),
        _fact("f-longer", text="a longer line"),
        _fact("e-older", day=-1, text="x"),
        _fact("d-newer", day=1, text="a much longer line than the rest"),
        _fact("c-project", project=True, day=-5, text="a very long project line here"),
        _fact("b-pin-global", pin=True, day=-9),
        _fact("a-pin-project", pin=True, project=True, day=-9, text="much longer than the pinned global one"),
    ]
    _rng(7).shuffle(facts)
    ranked = [f.id for f in sorted(facts, key=lambda f: recall.rank_key(f, f.line))]
    assert ranked == [
        "a-pin-project",  # 1. pinned, 2. project before global
        "b-pin-global",
        "c-project",  # 2. project beats a newer global fact
        "d-newer",  # 3. a later day first, however long
        "g-id-a",  # 4. shorter first; 5. then by id
        "h-id-b",
        "f-longer",
        "e-older",
    ]


def test_same_day_ties_fall_through_to_shorter() -> None:
    early = _fact("b", text="a longer line of text")
    late = _fact("a", text="short")
    late = recall.Fact(**{**late.__dict__, "note": Note(Path("a"), {}, "short", NOW + 3600)})
    early = recall.Fact(**{**early.__dict__, "note": Note(Path("b"), {}, "long", NOW + 60)})
    assert sorted([early, late], key=lambda f: recall.rank_key(f, f.line))[0].id == "a"


def test_a_project_snapshot_ranks_its_own_facts_first_in_every_tier(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    p = cfg.cloud_project / "projects" / "shop"
    local = "The staging host for this scope sits behind the office VPN and nobody else."
    write_note(g, "g", "Global fact.", mtime=NOW, sensitivity="cloud", reviewed="2026-12-01")
    write_note(p, "s", "Shop fact.", mtime=NOW - 30 * recall.DAY, sensitivity="cloud", reviewed="2026-12-01")
    write_note(g, "gl", local, mtime=NOW, sensitivity="local")
    write_note(p, "sl", local + " Shop.", mtime=NOW - 30 * recall.DAY, sensitivity="local")
    data = recall.build(cfg, "shop").data
    for tier in recall.TIERS:
        assert Path(_ids(data, tier)[0]).parent.name == "shop", tier


# --- the tiers ---------------------------------------------------------------------------------


def _big_store(cfg: Config, write_note, n: int = 167, chars: int = 1500) -> None:  # type: ignore[no-untyped-def]
    rng = _rng(167)
    g = cfg.cloud_project / "global"
    for i in range(n):
        body = _prose(rng, chars) if i % 3 else _prose(rng, chars * 2).replace(". ", "; ")  # some one-liners
        write_note(
            g,
            f"fact-{i:03d}",
            body,
            mtime=NOW - (i % 4) * recall.DAY,
            title=f"Fact {i}",
            sensitivity="cloud",
            reviewed="2026-12-01",
        )


def test_167_facts_of_1500_chars_give_at_least_ten_in_2000_chars(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _big_store(cfg, write_note)
    data = recall.build(cfg, "global").data
    counts = recall.tier_counts(data, 2000)
    for tier in ("cloud_reviewed", "cloud"):
        assert counts[f"{tier}_facts"] == 167
        assert counts[f"{tier}_facts"] - counts[f"{tier}_cut"] >= 10
        assert all(recall.harness_len(t) <= config.RECALL_LINE_CHARS for t in _texts(data, tier))
    kept, _ = recall.cut_to_budget(_texts(data, "cloud"), 2000)
    assert kept >= 10
    assert counts["cloud_chars"] < 167 * config.RECALL_LINE_CHARS  # was ~1,500 each


def test_the_cut_lands_on_whole_lines(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _big_store(cfg, write_note, n=40)
    texts = _texts(recall.build(cfg, "global").data, "cloud")
    for budget in (199, 200, 1000, 2000, 2001):
        kept, cut = recall.cut_to_budget(texts, budget)
        assert kept + cut == len(texts)
        assert sum(recall.harness_len(t) for t in texts[:kept]) <= budget
        assert kept == len(texts) or sum(recall.harness_len(t) for t in texts[: kept + 1]) > budget
        assert kept >= budget // config.RECALL_LINE_CHARS


def test_the_local_tier_keeps_full_text_and_its_fingerprints(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    body = _prose(_rng(3), 1500)
    write_note(cfg.local_project / "global", "box", body, title="Box")
    data = recall.build(cfg, "global").data
    assert _texts(data, "local") == [f"Box: {' '.join(body.split())}"]
    assert data["fingerprints"]["hashes"] == recall.fingerprints(_texts(data, "local"))


def test_held_back_facts_stay_out_and_the_scan_sees_the_whole_fact(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    g = cfg.cloud_project / "global"
    long_head = "This first sentence is long enough to fill the whole compact line on its own. " * 4
    write_note(g, "deep", long_head + f"Later: {SECRET_LINE}", title="Deep", sensitivity="cloud")
    write_note(g, "desc", "Plain body.", title="Desc", sensitivity="cloud", description=f"see {SECRET_LINE}")
    write_note(g, "fine", "Fine.", title="Fine", sensitivity="cloud")
    note = store.read_note(g / "deep.md")
    assert note is not None
    deep = recall.compact_text(note)
    assert "PASSWORD" not in deep  # the secret is past the compact line...
    built = recall.build(cfg, "global", scan.Scanner(use_detect_secrets=False))
    assert _ids(built.data, "cloud") == ["memory/global/fine.md"]  # ...and still held back
    assert built.held_back == 2  # and a secret only in `description:` too


def test_a_snapshot_is_valid_and_the_same_every_time(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _big_store(cfg, write_note, n=30)
    write_note(cfg.cloud_project / "projects" / "shop", "s", "Shop.", sensitivity="cloud")
    for name in ("global", "shop"):
        first = recall.build(cfg, name, now=NOW).data
        assert recall.validate(first, name) == []
        assert all(t.strip() and "\n" not in t for tier in recall.TIERS for t in _texts(first, tier))
        assert recall.serialize(first) == recall.serialize(recall.build(cfg, name, now=NOW).data)
        assert first["schema"] == 1  # the format did not change: llm-harness reads it as before
    reviewed = recall.build(cfg, "global").data
    assert set(_ids(reviewed, "cloud_reviewed")) <= set(_ids(reviewed, "cloud"))


def test_the_harness_fixture_schema_still_describes_the_snapshot() -> None:
    schema = json.loads((FIXTURES / "harness-schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["schema"]["const"] == recall.SCHEMA == 1
    assert schema["$defs"]["facts"]["items"]["required"] == ["id", "text"]


def test_line_chars_changes_the_line_length(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _big_store(cfg, write_note, n=12)
    short = Config(**{**cfg.__dict__, "recall": RecallConfig(line_chars=100)})
    texts = _texts(recall.build(short, "global").data, "cloud")
    assert max(recall.harness_len(t) for t in texts) <= 100
    assert recall.cut_to_budget(texts, 2000)[0] >= 12


def test_config_reads_line_chars(env: dict[str, str], tmp_path: Path) -> None:
    cdir = Path(env["XDG_CONFIG_HOME"]) / "memlane"
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "config.toml").write_text("[recall]\nline_chars = 160\n", encoding="utf-8")
    assert config.load(env).recall.line_chars == 160
    for bad in ("79", "2001", "true", '"200"'):
        (cdir / "config.toml").write_text(f"[recall]\nline_chars = {bad}\n", encoding="utf-8")
        with pytest.raises(config.ConfigError, match="line_chars"):
            config.load(env)
    assert config.load({**env, "XDG_CONFIG_HOME": str(tmp_path / "none")}).recall.line_chars == 200


# --- metrics -----------------------------------------------------------------------------------


def test_refresh_records_what_now_fits_and_stats_shows_it(cfg: Config, write_note) -> None:  # type: ignore[no-untyped-def]
    _big_store(cfg, write_note)
    result = recall.refresh(cfg)
    g = result.per_scope["global"]
    assert g["cloud_facts"] == 167 and g["cloud_facts"] - g["cloud_cut"] >= 10
    rows = [{"cmd": "recall", "scopes": {"global": g}}]
    tiers = stats._tiers(rows)
    assert tiers["global"]["cloud_fit"] == g["cloud_facts"] - g["cloud_cut"]
