"""The scope of a working directory: `project:<slug>`, where the slug is the git root's folder name.

scopes.toml (in the config folder) can override it:

    [roots]                      # git root -> slug
    "~/code/acme/api" = "acme-api"

    [folders]                    # Claude Code auto-memory folder -> slug (used by migrate)
    "-home-you-code-api" = "api"

Without an override, two roots with the same folder name get the parent's name in front
(`acme-api`); a known root keeps its slug. No subprocess: the git root is found by walking up.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import paths

_UNSAFE = re.compile(r"[^a-z0-9._-]+")
# The recall snapshot contract (design 8.1, llm-harness #40): lower case, starts with a letter or
# digit, at most 64 characters, no "..", and never `global` (that name is the global snapshot).
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
RESERVED = ("global",)


def git_root(cwd: Path) -> Path | None:
    """The nearest folder at or above cwd that holds `.git` (a folder, or a file for submodules)."""
    try:
        here = cwd.resolve()
    except OSError:
        return None
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return None


def valid_slug(slug: str) -> bool:
    return bool(SLUG_RE.match(slug)) and ".." not in slug and slug not in RESERVED


def clean_slug(text: str) -> str:
    """A valid slug from any folder name: lower case, unsafe runs to `-`, at most 64 characters."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = _UNSAFE.sub("-", ascii_text.lower())
    while ".." in slug:
        slug = slug.replace("..", ".")
    slug = slug.lstrip("._-")[:64].rstrip("._-") or "root"
    if slug in RESERVED:
        slug = f"{slug}-repo"
    return slug


def _roots(scopes: Mapping[str, Any], env: Mapping[str, str] | None) -> dict[Path, str]:
    raw = scopes.get("roots") or {}
    if not isinstance(raw, dict):
        return {}
    return {paths.expand(k, env): clean_slug(str(v)) for k, v in raw.items()}


def slug_for(root: Path, scopes: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    known = _roots(scopes, env)
    if root in known:
        return known[root]
    slug = clean_slug(root.name)
    if slug in known.values():  # the name is taken by another root: prepend the parent
        slug = clean_slug(f"{root.parent.name}-{root.name}")
    return slug


def scope_of(cwd: Path, scopes: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str | None:
    """`project:<slug>` for a folder inside a git root, else None (global only)."""
    root = git_root(cwd)
    if root is None:
        return None
    return "project:" + slug_for(root, scopes, env)


def folder_overrides(scopes: Mapping[str, Any]) -> dict[str, str]:
    raw = scopes.get("folders") or {}
    return {str(k): clean_slug(str(v)) for k, v in raw.items()} if isinstance(raw, dict) else {}
