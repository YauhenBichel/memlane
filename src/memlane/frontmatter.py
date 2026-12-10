"""A small, strict reader for the YAML frontmatter of Markdown notes.

memlane depends on no YAML library. Notes (Basic Memory's format) and Claude
Code's auto-memory files use a flat subset: `key: value` lines, quoted strings,
`[a, b]` lists, `- item` block lists, one level of nested mapping, and `|` or
`>` block scalars. Anything else is kept as its raw string, never executed.
"""

from __future__ import annotations

import json
from typing import Any

_BLOCK = ("|", "|-", "|+", ">", ">-", ">+")


_KEYWORDS: dict[str, Any] = {"true": True, "yes": True, "false": False, "no": False, "null": None, "~": None}


def _quoted(value: str) -> Any:
    if value[0] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return value[1:-1].replace("''", "'")


def _scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return _quoted(value)
    if value[0] == "[" and value[-1] == "]":
        inner = value[1:-1].strip()
        return [_scalar(v) for v in inner.split(",")] if inner else []
    if value.lower() in _KEYWORDS:
        return _KEYWORDS[value.lower()]
    return value.split(" #", 1)[0].rstrip()  # drop a trailing comment


def split(text: str) -> tuple[list[str] | None, str]:
    """(frontmatter lines, body); None when the text has no frontmatter."""
    if not text.startswith("---"):
        return None, text
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], "\n".join(lines[i + 1 :])
    return None, text


def _nested(existing: Any, stripped: str) -> Any:
    """Add one indented line (a `- item` or a `key: value`) to the value of the current key."""
    if stripped.startswith("- ") or stripped == "-":
        items = existing if isinstance(existing, list) else []
        items.append(_scalar(stripped[1:]))
        return items
    if ":" in stripped:
        mapping = existing if isinstance(existing, dict) else {}
        k, _, v = stripped.partition(":")
        mapping[k.strip()] = _scalar(v)
        return mapping
    return existing


class _Reader:
    def __init__(self) -> None:
        self.meta: dict[str, Any] = {}
        self.current: str | None = None
        self.block: list[str] | None = None

    def top(self, raw: str) -> None:
        key, sep, value = raw.partition(":")
        self.current = key.strip() if sep else None
        if self.current is None:
            return
        if value.strip() in _BLOCK:
            self.block = []
            self.meta[self.current] = ""
        else:
            self.meta[self.current] = _scalar(value)

    def line(self, raw: str) -> None:
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if self.block is not None and self.current is not None and (indent > 0 or not stripped):
            self.block.append(stripped)
            self.meta[self.current] = "\n".join(self.block).strip()
            return
        self.block = None
        if not stripped or stripped.startswith("#"):
            return
        if indent == 0:
            self.top(raw)
        elif self.current is not None:
            self.meta[self.current] = _nested(self.meta.get(self.current), stripped)


def parse(text: str) -> tuple[dict[str, Any], str]:
    """(metadata, body). A text without a closed frontmatter block has no metadata."""
    fm, body = split(text)
    if fm is None:
        return {}, text
    reader = _Reader()
    for raw in fm:
        reader.line(raw)
    return reader.meta, body


def get(meta: dict[str, Any], key: str) -> Any:
    """A key at the top level, or inside `metadata:` (Claude Code's newer auto-memory files)."""
    if key in meta and meta[key] is not None:
        return meta[key]
    nested = meta.get("metadata")
    if isinstance(nested, dict):
        return nested.get(key)
    return None
