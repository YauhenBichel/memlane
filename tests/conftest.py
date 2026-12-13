"""Shared fixtures. Every home folder, store and note here is made up and lives under tmp_path."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from memlane import config, stats, store
from memlane.config import Config


@pytest.fixture(autouse=True)
def _no_real_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test without the fake user writes no metrics line (it would land in the real state folder);
    the `env` fixture turns them back on, under tmp_path."""
    monkeypatch.setenv("MEMLANE_METRICS", "0")
    monkeypatch.setattr(stats, "fetch_hops", _no_hops)  # no test asks the real llm-hops


def _no_hops(cfg: Config, since: float) -> dict[str, object]:
    return {"status": "unavailable", "reason": "tests"}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A fake user: HOME and the XDG folders under tmp_path, also set in os.environ."""
    home = tmp_path / "home"
    home.mkdir()
    values = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "PATH": "/usr/bin:/bin",
    }
    for key in (
        "MEMLANE_HOME",
        "MEMLANE_BM",
        "MEMLANE_LLM_HARNESS_RULES",
        "CLAUDE_CONFIG_DIR",
        "MEMLANE_METRICS",
        "HARNESS_MEMORY_TIER_CHARS",
        "LLM_HOPS_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


@pytest.fixture
def cfg(env: dict[str, str]) -> Config:
    """A loaded config with both store projects created (no git, no Basic Memory)."""
    loaded = config.load(env)
    for project in (loaded.cloud_project, loaded.local_project):
        store.create_project(project)
    return loaded


NoteWriter = Callable[..., Path]


def _yaml(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


@pytest.fixture
def write_note() -> NoteWriter:
    def write(folder: Path, name: str, body: str, mtime: float | None = None, **meta: object) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        head = "".join(f"{k}: {_yaml(v)}\n" for k, v in meta.items())
        path = folder / f"{name}.md"
        path.write_text(f"---\n{head}---\n{body}\n" if meta else f"{body}\n", encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    return write
