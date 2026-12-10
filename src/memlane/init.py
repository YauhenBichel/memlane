"""`memlane init`: create the store, its two git repositories and config.toml; optionally Basic Memory.

Safe to run again: it creates what is missing and leaves what exists alone.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from . import bm, paths, store
from .config import Config, render_default

Ask = Callable[[str], bool]

STORE_HOOK = '''#!/usr/bin/env python3
"""memlane: refuse a commit that adds secrets or private data to this store (fails closed)."""
import os, shutil, subprocess, sys
from pathlib import Path

exe = os.environ.get("MEMLANE_BIN") or shutil.which("memlane")
fallback = Path.home() / ".local" / "bin" / "memlane"
if not exe and fallback.is_file():
    exe = str(fallback)
if not exe:
    sys.stderr.write("memlane is not installed, so this commit cannot be scanned; refusing it.\\n")
    sys.exit(1)
sys.exit(subprocess.call([exe, "scan", "--staged"]))
'''

EXAMPLE_FACT = """---
title: Preferred test runner
type: preference
scope: global
sensitivity: cloud
pin: true
---
Run Python tests with `uv run pytest`.
"""


def _say(text: str) -> None:
    print(text)


def ask_tty(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _git_init(project: Path, runner: bm.Runner) -> None:
    if not (project / ".git").exists():
        if shutil.which("git") is None:
            _say(f"  git not found: {project} is not a git repository (history and the commit scan are off)")
            return
        runner(["git", "init", "-q", str(project)], dict(os.environ))
    hooks = project / ".git" / "hooks"
    if hooks.is_dir():
        hook = hooks / "pre-commit"
        hook.write_text(STORE_HOOK, encoding="utf-8")
        hook.chmod(0o755)


def write_config(cfg: Config, store_root: Path, search: str = "text") -> bool:
    if cfg.config_file.exists():
        return False
    paths.make_private_dir(cfg.config_dir)
    fd = os.open(cfg.config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(render_default(store_root, search))
    return True


def create_store(cfg: Config, runner: bm.Runner = bm.run) -> None:
    synced = paths.synced_folder(cfg.store)
    if synced:
        _say(f"  warning: {cfg.store} is inside a {synced} folder; its notes would leave this machine")
    paths.make_private_dir(cfg.store)
    for project in (cfg.cloud_project, cfg.local_project):
        store.create_project(project)
        _git_init(project, runner)
    paths.make_private_dir(cfg.state_dir)


def with_basic_memory(cfg: Config, yes: bool, ask: Ask, runner: bm.Runner, hybrid_search: bool) -> int:
    _say(bm.INSTALL_NOTE)
    exe = bm.find_bm(cfg)
    if exe is None:
        _say("  install: " + " ".join(bm.INSTALL_CMD))
        if not (yes or ask("Install Basic Memory now?")):
            _say("  skipped Basic Memory; memlane works without it")
            return 0
        result = runner(bm.INSTALL_CMD, dict(os.environ))
        if result.code != 0:
            _say(
                f"  install failed (exit {result.code}); install it yourself, then rerun"
                " `memlane init --with basic-memory`"
            )
            return 1
        exe = bm.find_bm(cfg)
        if exe is None:
            _say("  installed, but `bm` is not on PATH; set basic_memory.bm_path in config.toml")
            return 1
    elif not (yes or ask(f"Configure Basic Memory at {exe} for memlane?")):
        return 0
    for project_dir in (bm.cloud_dir(cfg), bm.local_dir(cfg), bm.home_dir(cfg)):
        paths.make_private_dir(project_dir)
    for argv, project in bm.setup_steps(cfg, exe, hybrid_search=hybrid_search):
        result = runner(argv, bm.env_for(cfg, project))
        if result.code != 0 and "already exists" not in result.out:
            _say(f"  `{' '.join(argv[1:])}` failed (exit {result.code})")
            return 1
    for project in (paths.PROJECT_CLOUD, paths.PROJECT_LOCAL):
        problem = bm.check_config_dir(cfg, project)
        if problem:
            _say(f"  check failed, the memory tools stay off: {problem}")
            return 1
    _say(f"  Basic Memory: `memory` and `memory-local` each have their own config in {cfg.state_dir / 'bm'}")
    return 0


def run(
    cfg: Config,
    yes: bool = False,
    with_bm: bool = False,
    hybrid_search: bool = False,
    ask: Ask = ask_tty,
    runner: bm.Runner = bm.run,
) -> int:
    _say(f"memlane init: store {cfg.store}")
    if hybrid_search:
        cfg = dataclasses.replace(cfg, bm_search="hybrid")
    create_store(cfg, runner)
    if write_config(cfg, cfg.store, cfg.bm_search):
        _say(f"  wrote {cfg.config_file}")
    elif hybrid_search:
        _say(f'  note: also set `search = "hybrid"` under [basic_memory] in {cfg.config_file}')
    if with_bm and with_basic_memory(cfg, yes, ask, runner, hybrid_search) != 0:
        return 1
    example = cfg.cloud_project / "global" / "preferred-test-runner.md"
    _say("")
    _say(f"Done. Write a global fact as a Markdown file in {example.parent}, for example {example.name}:")
    _say("")
    _say(EXAMPLE_FACT)
    _say("Only `sensitivity: cloud` notes in memory/ reach Claude Code. Put private ones in memory-local/.")
    _say("Then start a new Claude Code session with the memlane plugin, or try `memlane brief`.")
    return 0
