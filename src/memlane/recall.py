"""Recall snapshots for llm-harness: `<recall dir>/<scope>.json`, one per scope (design 8, 8.1, R8).

llm-harness never runs memlane or Basic Memory on its request path; it reads these files. Each holds
three whole tiers of facts and the fingerprints of the local ones:

- `cloud_reviewed`: cloud facts with `reviewed:` set (decision M6); the only tier llm-harness adds
  before its routing decision, so it may reach any rung;
- `cloud`: every cloud fact (a superset of `cloud_reviewed`, same ids);
- `local`: facts that may reach only the local model; llm-harness adds them only to a request the
  caller locked to the local model;
- `fingerprints`: SHA-256 (first 8 bytes) of every 8-word window of every `local` fact. llm-harness
  holds any cloud-bound request that contains one on the local model (rule MEM-LOCAL).

`global.json` holds the global facts; `<slug>.json` the project's and the global ones. Tiers are
written whole, never cut: llm-harness cuts each tier to its own budget (HARNESS_MEMORY_TIER_CHARS,
2,000 characters by default) by whole facts from the front, stopping at the first that does not fit,
so the order is the rank (`rank_key`). In the two cloud tiers each fact is one compact line of at
most `[recall] line_chars` (200) characters, `compact_text`, so at least ten fit; the full fact stays
in the store. The local tier keeps each fact's full text, which is what its fingerprints are
computed over. The directory is 0700, each file 0600, written by temp file and rename.

The contract is `docs/recall-snapshot.md` and `contracts/recall-snapshot.v1.schema.json`; the
fingerprint vectors in `contracts/fingerprint-vectors.json` are normative.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import time
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from . import __version__, frontmatter, paths, scopes
from .config import RECALL_LINE_CHARS, RECALL_LINE_MAX, Config
from .scan import Scanner
from .store import Note, notes_in

SCHEMA = 1
ALGORITHM = "sha256-64"
WORDS = 8
TIERS = ("cloud_reviewed", "cloud", "local")
# llm-harness's defaults (src/recall.ts). memlane only reports against them; it never cuts.
TIER_CHARS = 2000
MAX_BYTES = 4 * 1024 * 1024
GLOBAL = "global"

_WORD = re.compile(r"[^\W_]+")
_HASH = re.compile(r"^[0-9a-f]{16}$")


# --- fingerprints ------------------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    """The words as the fingerprint sees them: NFKC, lower case, runs of Unicode letters or digits."""
    return _WORD.findall(unicodedata.normalize("NFKC", text).lower())


def shingle_hashes(text: str) -> list[str]:
    """One hash per window of 8 consecutive words; none for a text under 8 words."""
    words = words_of(text)
    return [
        hashlib.sha256(" ".join(words[i : i + WORDS]).encode("utf-8")).hexdigest()[:16]
        for i in range(len(words) - WORDS + 1)
    ]


def fingerprints(texts: Iterable[str]) -> list[str]:
    return sorted({h for text in texts for h in shingle_hashes(text)})


def guarded(text: str) -> bool:
    """True when the fingerprint can catch a verbatim copy of this text (8 words or more)."""
    return len(words_of(text)) >= WORDS


def vectors() -> dict[str, Any]:
    raw = resources.files("memlane.contracts").joinpath("fingerprint-vectors.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(raw)
    return data


def check_vectors() -> list[str]:
    """Where this implementation disagrees with the normative vectors (empty when it agrees)."""
    data = vectors()
    wrong = []
    for i, v in enumerate(data["vectors"]):
        if words_of(v["text"]) != v["words"] or shingle_hashes(v["text"]) != v["hashes"]:
            wrong.append(f"vector {i}")
    return wrong


def schema_text() -> str:
    return resources.files("memlane.contracts").joinpath("recall-snapshot.v1.schema.json").read_text("utf-8")


# --- which facts go where ----------------------------------------------------------------------


@dataclass(frozen=True)
class Fact:
    id: str  # the note's path in the store; stable across snapshots and tiers
    text: str  # the whole fact, `<title>: <body>`; the local tier and the scan use it
    local: bool
    reviewed: bool
    note: Note
    project: bool = False  # from projects/<slug>/, not global/
    line: str = ""  # the compact line the cloud tiers carry (`compact_text`)


@dataclass
class Built:
    data: dict[str, Any]
    held_back: int = 0  # cloud facts left out because the scan found something
    skipped: int = 0  # cloud facts whose `scope:` disagrees with their folder (never briefed either)
    unguarded: list[str] = field(default_factory=list)  # local facts under 8 words


def file_scope(scope: str) -> str:
    """`global` -> `global`, `project:<slug>` -> `<slug>`: the snapshot's file name and `scope` field."""
    return scope.partition(":")[2] if scope.startswith("project:") else scope


def store_scope(name: str) -> str:
    return GLOBAL if name == GLOBAL else f"project:{name}"


def valid_name(name: str) -> bool:
    return name == GLOBAL or scopes.valid_slug(name)


def fact_text(note: Note) -> str:
    """As the briefing shows it, on one line: `<title>: <body>`."""
    return f"{note.title}: {' '.join(note.text.split())}"


# --- the compact line (cloud tiers) ------------------------------------------------------------

ELLIPSIS = "\u2026"
REF_STEM_CHARS = 60  # a longer note name is cut; its first 60 characters still find the file
_MARKUP = re.compile(r"^(?:[#>*+\-]+|\d+[.)])\s*")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _fold(text: str) -> str:
    return " ".join(text.split())


def summary(note: Note) -> str:
    """The fact in one sentence: its `description:` when it has one (Claude Code's memory files and
    migrated notes do), else the first sentence of the first line of its body that is not the title."""
    description = frontmatter.get(note.meta, "description")
    if isinstance(description, str) and description.strip():
        return _fold(description)
    title = _fold(note.title).lower()
    for raw in note.text.splitlines():
        # A line can be a whole 3 KB fact; no compact line is longer than RECALL_LINE_MAX.
        line = _fold(_MARKUP.sub("", raw.strip()[: 2 * RECALL_LINE_MAX]))
        if not line or line.lower() == title:
            continue
        end = _SENTENCE_END.search(line, 1)
        return line[: end.end()] if end else line
    return ""


def _clip(text: str, room: int) -> str:
    """`text` cut to `room` characters (as llm-harness counts them), at a word if one is near,
    with an ellipsis when anything was cut."""
    if harness_len(text) <= room:
        return text
    if text.isascii():
        head = text[: room - 1]
    else:
        out: list[str] = []
        used = 0
        for ch in text:
            size = 2 if ord(ch) > 0xFFFF else 1
            if used + size > room - 1:
                break
            out.append(ch)
            used += size
        head = "".join(out)
    space = head.rfind(" ")
    if space >= len(head) * 2 // 3:  # do not throw away more than a third to end on a word
        head = head[:space]
    return head.rstrip(" ,;:-") + ELLIPSIS


def compact_text(note: Note, limit: int = RECALL_LINE_CHARS) -> str:
    """One line of at most `limit` characters: `<title>: <summary> (note: <file name>)`.

    The summary is left out when it only repeats the title, and the title when the summary starts
    with it. The note's file name lets a reader (or the model, through Basic Memory) find the full
    fact. Deterministic: the same note always gives the same line."""
    stem = note.path.stem
    ref = f" (note: {_clip(stem, REF_STEM_CHARS)})"
    title, gist = _fold(note.title), summary(note)
    if not gist or gist.lower() == title.lower():
        head = title
    elif gist.lower().startswith(title.lower()):
        head = gist
    else:
        head = f"{title}: {gist}"
    return _clip(head, limit - harness_len(ref)) + ref


# --- the rank inside a tier --------------------------------------------------------------------

DAY = 86_400


def rank_key(fact: Fact, text: str) -> tuple[bool, bool, int, int, str]:
    """The order inside every tier, the same for all three:

    1. `pin: true` first (the note schema's one priority field);
    2. the snapshot's project facts before global ones (a project snapshot holds both);
    3. updated on a later day first (file modification time, UTC days, so that a batch written
       together, such as a migration, ties and falls through to the next rule);
    4. the shorter line in this tier first, so more facts fit;
    5. the id, so that the order never depends on the file system.
    """
    return (not fact.note.pin, not fact.project, -int(fact.note.mtime // DAY), harness_len(text), fact.id)


def _reviewed(note: Note) -> bool:
    value = frontmatter.get(note.meta, "reviewed")
    return value is not None and str(value).strip() != ""


def _facts_in(cfg: Config, folder: str, scope: str) -> tuple[list[Fact], int]:
    """Facts of one scope folder in both store projects, and how many cloud facts sit in the wrong scope."""
    out: list[Fact] = []
    line_chars = cfg.recall.line_chars
    wrong_scope = 0
    for project in (cfg.cloud_project, cfg.local_project):
        for note in notes_in(project / folder):
            if note.type == "session" or not note.text:
                continue
            # M4: anything not exactly `sensitivity: cloud`, and all of memory-local/, is local.
            local = project == cfg.local_project or note.sensitivity != "cloud"
            if not local and note.scope not in ("", scope):
                wrong_scope += 1  # as in the briefing: not recalled to a cloud model
                continue
            # A local fact whose `scope:` disagrees still goes in its folder's snapshot, so it is guarded.
            out.append(
                Fact(
                    id=str(note.path.relative_to(cfg.store)),
                    text=fact_text(note),
                    local=local,
                    reviewed=_reviewed(note),
                    note=note,
                    project=folder != GLOBAL,
                    line="" if local else compact_text(note, line_chars),
                )
            )
    return out, wrong_scope


# --- one scan per fact, and the clean-verdict cache (row 160) ---------------------------------


def scanned_text(fact: Fact) -> str:
    """What the scan sees for a cloud fact: the whole fact, then the line the cloud tiers carry."""
    return f"{fact.text}\n{fact.line}" if fact.line else fact.text


CACHE_FILE = "recall-scan-cache.v1"  # in the state folder; not *.json, so never taken for a snapshot
CACHE_SCHEMA = 1
CACHE_MAX = 50_000  # hashes; a partial refresh keeps old ones up to this, a full refresh prunes
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ScanCache:
    """The fact texts a scanner has already found clean, as keyed hashes: no text, title or path.

    Only clean verdicts are kept, so a fact with a scan hit is scanned again on every refresh and
    no entry can let a flagged fact through. Each hash is SHA-256 over the scanner's identity and
    the exact text the snapshot would carry, so an edited fact, other rules or another version of
    detect-secrets match nothing and are scanned. The file is 0600 in the 0700 state folder; a file
    that is not a private regular file of this user, or not of this scanner, is ignored."""

    def __init__(self, path: Path, identity: str, known: Iterable[str] = ()) -> None:
        self.path = path
        self.identity = identity
        self._known = set(known)
        self._used: set[str] = set()
        self._added = False

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.identity}\0{text}".encode()).hexdigest()

    def __len__(self) -> int:
        return len(self._known)

    def clean(self, text: str) -> bool:
        """This exact text was found clean by this scanner before."""
        key = self._key(text)
        if key in self._known:
            self._used.add(key)
            return True
        return False

    def remember_clean(self, text: str) -> None:
        key = self._key(text)
        self._used.add(key)
        if key not in self._known:
            self._known.add(key)
            self._added = True

    @classmethod
    def load(cls, state_dir: Path, scanner: Scanner, uid: int | None = None) -> ScanCache:
        path = state_dir / CACHE_FILE
        empty = cls(path, scanner.identity)
        try:
            st = path.lstat()
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != (os.getuid() if uid is None else uid)
                or stat.S_IMODE(st.st_mode) & 0o077
                or st.st_size > CACHE_MAX * 80
            ):
                return empty
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return empty
        if (
            not isinstance(data, dict)
            or data.get("schema") != CACHE_SCHEMA
            or data.get("scanner") != empty.identity
            or not isinstance(data.get("clean"), list)
            or not all(isinstance(h, str) and _SHA256.match(h) for h in data["clean"])
        ):
            return empty
        return cls(path, empty.identity, data["clean"])

    def save(self, prune: bool) -> bool:
        """Write the hashes seen clean (all of them, or on `prune` only those this refresh used).
        Returns False when nothing needed writing or the file could not be written; the cache only
        saves time, so a refresh never fails on it."""
        keep = self._used if prune or len(self._known) > CACHE_MAX else self._known
        if not self._added and keep == self._known:
            return False
        blob = json.dumps({"schema": CACHE_SCHEMA, "scanner": self.identity, "clean": sorted(keep)})
        try:
            paths.make_private_dir(self.path.parent)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".memlane-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(blob + "\n")
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            return False
        self._known = set(keep)
        self._added = False
        return True


@dataclass
class Shared:
    """What one refresh works out once and reuses for every scope: the parsed folders (global is
    in every snapshot), the scan verdicts by text, and the fingerprints of each local fact."""

    cache: ScanCache | None = None
    folders: dict[str, tuple[list[Fact], int]] = field(default_factory=dict)
    verdicts: dict[str, bool] = field(default_factory=dict)  # True: the scan found something
    shingles: dict[str, list[str]] = field(default_factory=dict)
    scanned: int = 0
    cached: int = 0

    def facts_in(self, cfg: Config, folder: str, scope: str) -> tuple[list[Fact], int]:
        if folder not in self.folders:
            self.folders[folder] = _facts_in(cfg, folder, scope)
        return self.folders[folder]

    def hit(self, scanner: Scanner, fact: Fact) -> bool:
        """Scan the whole fact (title and body) together with the compact line the snapshot carries
        (which can add the `description:` and the file name): one scan, and one cache entry, per
        fact per refresh."""
        text = scanned_text(fact)
        if text not in self.verdicts:
            if self.cache is not None and self.cache.clean(text):
                self.cached += 1
                self.verdicts[text] = False
            else:
                self.scanned += 1
                found = bool(scanner.scan_text(text))
                if not found and self.cache is not None:
                    self.cache.remember_clean(text)
                self.verdicts[text] = found
        return self.verdicts[text]

    def fingerprints(self, texts: Iterable[str]) -> list[str]:
        out: set[str] = set()
        for text in texts:
            if text not in self.shingles:
                self.shingles[text] = shingle_hashes(text)
            out.update(self.shingles[text])
        return sorted(out)


def _iso(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def build(
    cfg: Config,
    name: str,
    scanner: Scanner | None = None,
    now: float | None = None,
    shared: Shared | None = None,
) -> Built:
    """The snapshot of one scope (`global` or a project slug). Cloud facts with a scan hit are left out.

    `shared` carries what a refresh has already read and scanned, so each global fact is parsed,
    scanned and fingerprinted once per refresh, not once per scope."""
    shared = Shared() if shared is None else shared
    if not valid_name(name):
        raise ValueError(f"not a snapshot scope: {name!r}")
    facts, wrong = shared.facts_in(cfg, GLOBAL, GLOBAL)
    facts = list(facts)
    if name != GLOBAL:
        p_facts, p_wrong = shared.facts_in(cfg, f"projects/{name}", store_scope(name))
        facts += p_facts
        wrong += p_wrong
    held_back = 0
    cloud: list[Fact] = []
    local: list[Fact] = []
    for f in facts:
        if f.local:
            local.append(f)
        elif scanner is not None and shared.hit(scanner, f):
            held_back += 1
        else:
            cloud.append(f)
    cloud.sort(key=lambda f: rank_key(f, f.line))
    local.sort(key=lambda f: rank_key(f, f.text))

    def tier(facts: Iterable[Fact], compact: bool) -> list[dict[str, str]]:
        return [{"id": f.id, "text": f.line if compact else f.text} for f in facts]

    data: dict[str, Any] = {
        "schema": SCHEMA,
        "scope": name,
        "generated_at": _iso(time.time() if now is None else now),
        "generator": f"memlane {__version__}",
        "tiers": {
            "cloud_reviewed": tier((f for f in cloud if f.reviewed), compact=True),
            "cloud": tier(cloud, compact=True),
            "local": tier(local, compact=False),
        },
        "fingerprints": {
            "algorithm": ALGORITHM,
            "words": WORDS,
            "hashes": shared.fingerprints(f.text for f in local),
        },
    }
    return Built(
        data=data,
        held_back=held_back,
        skipped=wrong,
        unguarded=[f.id for f in local if not guarded(f.note.text)],
    )


# --- writing -----------------------------------------------------------------------------------


def serialize(data: Mapping[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _same(path: Path, data: Mapping[str, Any]) -> bool:
    """The file already says this (ignoring `generated_at`) and is private: no need to touch it."""
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
            return False
        old = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    if not isinstance(old, dict):
        return False
    old.pop("generated_at", None)
    new = dict(data)
    new.pop("generated_at", None)
    return bool(old == new)


def write(folder: Path, data: Mapping[str, Any]) -> str:
    """Write `<folder>/<scope>.json` atomically, 0600 in a 0700 folder.

    Returns `written`, `unchanged` or an error.

    A snapshot over 4 MiB is not written (llm-harness would ignore it, fingerprints too); the old file stays.
    """
    name = str(data["scope"])
    if not valid_name(name):
        raise ValueError(f"not a snapshot scope: {name!r}")
    paths.make_private_dir(folder)
    target = folder / f"{name}.json"
    if _same(target, data):
        return "unchanged"
    blob = serialize(data)
    if len(blob) > MAX_BYTES:
        return f"too big ({len(blob):,} bytes, limit {MAX_BYTES:,}); the previous snapshot stays"
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".memlane-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return "written"


def store_names(cfg: Config) -> list[str]:
    """`global` and every valid project slug with a folder in either store project."""
    names = {GLOBAL}
    for project in (cfg.cloud_project, cfg.local_project):
        base = project / "projects"
        if base.is_dir():
            names.update(p.name for p in base.iterdir() if p.is_dir() and scopes.valid_slug(p.name))
    return sorted(names)


@dataclass
class Refresh:
    status: str = "ok"  # ok | off | no-store
    lines: list[str] = field(default_factory=list)
    written: int = 0
    unchanged: int = 0
    removed: int = 0
    errors: int = 0
    held_back: int = 0
    scanned: int = 0  # fact texts scanned this refresh
    cached: int = 0  # fact texts the cache knew clean, not scanned again
    flagged: int = 0  # distinct cloud fact texts the scan held back
    ms: int = 0  # the whole refresh, in milliseconds
    # Per scope name, counts only (metrics, row 161): ms, notes and each tier's facts, chars, cut.
    per_scope: dict[str, dict[str, int]] = field(default_factory=dict)


def _ours(path: Path) -> bool:
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and str(data.get("generator", "")).startswith("memlane")


def harness_len(text: str) -> int:
    """A text's length as llm-harness counts it (JavaScript `text.length`: UTF-16 code units)."""
    if text.isascii():
        return len(text)
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF)  # outside the BMP: a surrogate pair


def cut_to_budget(texts: Iterable[str], chars: int) -> tuple[int, int]:
    """(kept, cut) as llm-harness's `cutToBudget` does it: whole facts from the front, stopping at
    the first that would pass the budget; that one and every fact after it never reach the model."""
    return _cut([harness_len(t) for t in texts], chars)


def _cut(sizes: list[int], chars: int) -> tuple[int, int]:
    kept = used = 0
    for size in sizes:
        if used + size > chars:
            break
        used += size
        kept += 1
    return kept, len(sizes) - kept


def tier_counts(data: Mapping[str, Any], tier_chars: int = TIER_CHARS) -> dict[str, int]:
    """Facts, characters and facts beyond llm-harness's per-tier budget, for each tier. Counts only."""
    out: dict[str, int] = {}
    tiers = data.get("tiers") or {}
    for tier in TIERS:
        sizes = [harness_len(str(f.get("text", ""))) for f in tiers.get(tier) or []]
        out[f"{tier}_facts"] = len(sizes)
        out[f"{tier}_chars"] = sum(sizes)
        out[f"{tier}_cut"] = _cut(sizes, tier_chars)[1]
    return out


def counts(data: Mapping[str, Any]) -> str:
    tiers = data.get("tiers") or {}
    parts = [f"{t} {len(tiers.get(t) or [])}" for t in TIERS]
    hashes = len((data.get("fingerprints") or {}).get("hashes") or [])
    return f"{', '.join(parts)}; {hashes} fingerprints"


def refresh(
    cfg: Config,
    scanner: Scanner | None = None,
    names: Iterable[str] | None = None,
    now: float | None = None,
) -> Refresh:
    """Rewrite snapshots: the named scopes, or every scope in the store (then also remove our own
    snapshots of scopes that are gone). Output names files and counts, never a fact's text.

    With a scanner, clean verdicts are kept in the state folder (`ScanCache`), so a refresh scans
    only the fact texts it has not seen clean before; without one nothing is held back."""
    if not cfg.recall.snapshots:
        return Refresh(status="off", lines=["recall snapshots are off ([recall] snapshots = false)"])
    if not cfg.cloud_project.is_dir() and not cfg.local_project.is_dir():
        return Refresh(status="no-store", lines=[f"no store at {cfg.store}; run `memlane init`"])
    began = time.perf_counter()
    folder = cfg.recall_dir
    every = names is None
    wanted = store_names(cfg) if names is None else sorted(set(names))
    result = Refresh()
    shared = Shared(cache=ScanCache.load(cfg.state_dir, scanner) if scanner is not None else None)
    for name in wanted:
        started = time.perf_counter()
        built = build(cfg, name, scanner, now, shared)
        outcome = write(folder, built.data)
        own = GLOBAL if name == GLOBAL else f"projects/{name}"
        result.per_scope[name] = {
            "ms": round((time.perf_counter() - started) * 1000),
            "notes": len(shared.folders.get(own, ([], 0))[0]),
            "held_back": built.held_back,
            "error": 0 if outcome in ("written", "unchanged") else 1,
            **(tier_counts(built.data, cfg.metrics.tier_chars) if cfg.metrics.enabled else {}),
        }
        result.held_back += built.held_back
        if outcome == "written":
            result.written += 1
        elif outcome == "unchanged":
            result.unchanged += 1
        else:
            result.errors += 1
        parts = [f"{name}.json: {outcome}", counts(built.data)]
        if built.held_back:
            parts.append(f"{built.held_back} cloud fact(s) held back by the scan (`memlane scan --all`)")
        result.lines.append("; ".join(parts))
    if every:
        for path in sorted(folder.glob("*.json")):
            if path.stem not in wanted and valid_name(path.stem) and _ours(path):
                path.unlink()
                result.removed += 1
                result.lines.append(f"{path.name}: removed (its scope is gone from the store)")
    if shared.cache is not None:
        shared.cache.save(prune=every)
        result.scanned, result.cached = shared.scanned, shared.cached
        result.flagged = sum(shared.verdicts.values())
        result.lines.append(f"scan: {shared.scanned} fact(s) scanned, {shared.cached} known clean")
    result.ms = round((time.perf_counter() - began) * 1000)
    return result


# --- checking (doctor, `memlane recall`) -------------------------------------------------------


def _facts_ok(value: Any, where: str) -> list[str]:
    if not isinstance(value, list):
        return [f"{where} is not a list"]
    for i, f in enumerate(value):
        if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not f["id"]:
            return [f"{where}[{i}] has no id"]
        if not isinstance(f.get("text"), str) or not f["text"].strip():
            return [f"{where}[{i}] has no text"]
    return []


def _validate_head(data: dict[str, Any], name: str) -> list[str]:
    errors = []
    if data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool):
        errors.append(f"schema is {data.get('schema')!r}, not {SCHEMA}")
    if data.get("scope") != name:
        errors.append("scope does not match the file name")
    elif not valid_name(name):
        errors.append("scope is not a valid name")
    errors += [
        f"{key} is not a string"
        for key in ("generated_at", "generator")
        if key in data and not isinstance(data[key], str)
    ]
    return errors


def _validate_fingerprints(fp: Any) -> list[str]:
    if not isinstance(fp, dict) or fp.get("algorithm") != ALGORITHM or fp.get("words") != WORDS:
        return [f"fingerprints missing or not {ALGORITHM} over {WORDS} words"]
    hashes = fp.get("hashes")
    if not isinstance(hashes, list) or not all(isinstance(h, str) and _HASH.match(h) for h in hashes):
        return ["fingerprints.hashes are not 16 lowercase hex characters each"]
    return []


def validate(data: Any, name: str) -> list[str]:
    """What breaks the schema (recall-snapshot.v1.schema.json) in a parsed snapshot named `<name>.json`."""
    if not isinstance(data, dict):
        return ["not a JSON object"]
    errors = _validate_head(data, name)
    tiers = data.get("tiers")
    if not isinstance(tiers, dict):
        errors.append("no tiers")
    else:
        for tier in TIERS:
            errors += _facts_ok(tiers.get(tier), f"tiers.{tier}")
    return errors + _validate_fingerprints(data.get("fingerprints"))


@dataclass
class FileCheck:
    name: str
    problems: list[str] = field(default_factory=list)  # llm-harness ignores or cannot fully use the file
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)


def _check_stat(path: Path, out: FileCheck, uid: int) -> bool:
    """Mode, owner, kind and size as llm-harness checks them. False when the content cannot be read."""
    try:
        st = path.lstat()
    except OSError as exc:
        out.problems.append(f"cannot stat ({type(exc).__name__})")
        return False
    if not stat.S_ISREG(st.st_mode):
        out.problems.append("not a regular file: no recall")
        return False
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o022:
        out.problems.append(f"mode {mode:o} is writable by group or others: llm-harness refuses it")
    elif mode & 0o044:
        out.warnings.append(
            f"mode {mode:o} lets other users read it (chmod 600, or `memlane recall --refresh`)"
        )
    if st.st_uid != uid:
        out.problems.append("owned by another user: llm-harness refuses it")
    if st.st_size > MAX_BYTES:
        out.problems.append(f"{st.st_size:,} bytes, over {MAX_BYTES:,}: no recall and no fingerprint guard")
        return False
    return True


def _local_texts(data: dict[str, Any]) -> list[str]:
    tiers = data.get("tiers")
    local = tiers.get("local") if isinstance(tiers, dict) else None
    if not isinstance(local, list):
        return []
    return [f["text"] for f in local if isinstance(f, dict) and isinstance(f.get("text"), str)]


def _published(data: dict[str, Any]) -> set[str]:
    fp = data.get("fingerprints")
    hashes = fp.get("hashes") if isinstance(fp, dict) else None
    return {h for h in hashes if isinstance(h, str)} if isinstance(hashes, list) else set()


def _check_fingerprints(data: dict[str, Any], out: FileCheck) -> None:
    own = set(fingerprints(_local_texts(data)))
    published = _published(data)
    if own - published:
        out.problems.append(
            f"{len(own - published)} fingerprint(s) of its local facts are missing:"
            " those facts are not guarded"
        )
    elif published - own:
        out.warnings.append(
            "fingerprints its local facts do not produce: llm-harness checks them the slow way"
        )


def _tier_sizes(data: dict[str, Any]) -> list[str]:
    out = [counts(data)]
    for tier in TIERS:
        chars = sum(len(f["text"]) for f in data["tiers"][tier])
        if chars > TIER_CHARS:
            out.append(
                f"{tier}: {chars:,} chars; llm-harness keeps the first {TIER_CHARS:,} by default"
                " (HARNESS_MEMORY_TIER_CHARS)"
            )
    return out


def check_file(path: Path, uid: int | None = None) -> FileCheck:
    """What llm-harness will make of one snapshot file. Names and counts only, never a fact's text."""
    out = FileCheck(path.name)
    if not _check_stat(path, out, os.getuid() if uid is None else uid):
        return out
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        out.problems.append("not JSON: no recall and no fingerprint guard")
        return out
    errors = validate(data, path.stem)
    if errors:
        out.problems.append("does not match the schema: no recall (" + "; ".join(errors) + ")")
    if isinstance(data, dict):
        _check_fingerprints(data, out)
        if not errors:
            out.info += _tier_sizes(data)
    return out


def unguarded_local(cfg: Config) -> list[str]:
    """Local facts (in global/ or projects/) under 8 words: MEM-LOCAL cannot catch a copy of them."""
    out: list[str] = []
    for name in store_names(cfg):
        folder = GLOBAL if name == GLOBAL else f"projects/{name}"
        facts, _ = _facts_in(cfg, folder, store_scope(name))
        out += [f.id for f in facts if f.local and not guarded(f.note.text)]
    return sorted(set(out))


def stale(cfg: Config, name: str) -> bool:
    """A note of this scope changed after its snapshot was written."""
    try:
        written = (cfg.recall_dir / f"{name}.json").stat().st_mtime
    except OSError:
        return True
    folders = [GLOBAL] + ([] if name == GLOBAL else [f"projects/{name}"])
    for project in (cfg.cloud_project, cfg.local_project):
        for folder in folders:
            base = project / folder
            if base.is_dir() and (
                base.stat().st_mtime > written or any(n.mtime > written for n in notes_in(base))
            ):
                return True
    return False
