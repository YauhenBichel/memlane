"""Where memlane keeps its config, its state and (by default) the store (review R7).

Config and tool state live in the XDG places, out of the store, so the store can
sit anywhere, be a git repository holding only facts, and survive removing the
tool. The same paths are used on macOS, so there is one documented place:

- config: `$XDG_CONFIG_HOME/memlane/` (default `~/.config/memlane/`): config.toml, scopes.toml
- state:  `$XDG_STATE_HOME/memlane/` (default `~/.local/state/memlane/`), mode 0700, never
  recalled: state.json, quarantine/, migrate/, recall/, recall-scan-cache.v1
- store:  `$MEMLANE_HOME`, else `store = ...` in config.toml, else `~/memlane`
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

APP = "memlane"
PROJECT_CLOUD = "memory"
PROJECT_LOCAL = "memory-local"
PROJECTS = (PROJECT_CLOUD, PROJECT_LOCAL)
SCOPE_DIRS = ("global", "projects", "history")

# Folder names of file-sync clients; a store inside one leaves the machine.
SYNCED_MARKERS = (
    "Library/Mobile Documents",
    "Library/CloudStorage",
    "Dropbox",
    "OneDrive",
    "Google Drive",
    "iCloud",
)


def home(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("HOME") or Path.home())


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_CONFIG_HOME")
    return (Path(base) if base else home(env) / ".config") / APP


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_STATE_HOME")
    return (Path(base) if base else home(env) / ".local" / "state") / APP


def cache_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_CACHE_HOME")
    return (Path(base) if base else home(env) / ".cache") / APP


def default_store(env: Mapping[str, str] | None = None) -> Path:
    return home(env) / APP


def expand(path: str | Path, env: Mapping[str, str] | None = None) -> Path:
    text = str(path)
    if text == "~" or text.startswith("~/"):
        text = str(home(env)) + text[1:]
    return Path(text)


def synced_folder(path: Path) -> str | None:
    """The sync client whose folder holds `path`, or None."""
    text = str(path)
    for marker in SYNCED_MARKERS:
        if f"/{marker}/" in text + "/":
            return marker
    return None


def make_private_dir(path: Path) -> None:
    """mkdir -p with mode 0700 on every directory it creates."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
