"""The store on disk: two projects of Markdown notes, read directly (design R6, P0 C1).

memlane never imports Basic Memory and never runs `bm` here: one `bm` call costs about
4 seconds (P0), and the briefing runs on every session start.

    <store>/memory/        sensitivity: cloud   (may reach Claude Code)
    <store>/memory-local/  sensitivity: local   (never leaves the machine)
        global/  projects/<slug>/  history/<slug>/
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import frontmatter, paths
from .scopes import valid_slug

MAX_NOTE_BYTES = 64 * 1024  # a fact is a few sentences; anything bigger is not read on the hot path
TYPE_ORDER = {"rule": 0, "preference": 1, "fact": 2, "reference": 3, "session": 4}


@dataclass(frozen=True)
class Note:
    path: Path
    meta: dict[str, Any]
    body: str
    mtime: float

    @property
    def title(self) -> str:
        value = frontmatter.get(self.meta, "title") or frontmatter.get(self.meta, "name")
        return str(value).strip() if value else self.path.stem

    @property
    def sensitivity(self) -> str:
        """`cloud` only when it says exactly that; missing or anything else counts as local (M4)."""
        value = frontmatter.get(self.meta, "sensitivity")
        return "cloud" if value == "cloud" else "local"

    @property
    def scope(self) -> str:
        value = frontmatter.get(self.meta, "scope")
        return str(value).strip() if value else ""

    @property
    def pin(self) -> bool:
        return frontmatter.get(self.meta, "pin") is True

    @property
    def type(self) -> str:
        value = frontmatter.get(self.meta, "type")
        return str(value) if value else "fact"

    @property
    def type_rank(self) -> int:
        return TYPE_ORDER.get(self.type, len(TYPE_ORDER))

    @property
    def text(self) -> str:
        return self.body.strip()


def read_note(path: Path) -> Note | None:
    """A note, or None when it is unreadable, too big or not UTF-8."""
    try:
        st = path.stat()
        if st.st_size > MAX_NOTE_BYTES:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    meta, body = frontmatter.parse(text)
    return Note(path=path, meta=meta, body=body, mtime=st.st_mtime)


def iter_md(root: Path) -> Iterator[Path]:
    """Every *.md file under root, sorted, skipping hidden folders (.git) and symlinks out of root."""
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):  # code-gate: ignore[algorithm/sort-in-loop]
        # each folder is visited once; sorting its entries makes the order stable
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if name.endswith(".md") and not path.is_symlink():
                yield path


def notes_in(folder: Path) -> list[Note]:
    out = []
    for path in iter_md(folder):
        note = read_note(path)
        if note is not None:
            out.append(note)
    return out


def scope_dir(project: Path, scope: str) -> Path | None:
    """The folder of a scope (`global` or `project:<slug>`), or None for a malformed scope."""
    if scope == "global":
        return project / "global"
    kind, _, slug = scope.partition(":")
    if kind == "project" and valid_slug(slug):
        return project / "projects" / slug
    return None


def project_ok(project: Path) -> bool:
    return all((project / d).is_dir() for d in ("global", "projects"))


def create_project(project: Path) -> None:
    paths.make_private_dir(project)
    for name in paths.SCOPE_DIRS:
        paths.make_private_dir(project / name)
