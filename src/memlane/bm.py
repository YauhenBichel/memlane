"""Basic Memory, the optional add-on, always as a subprocess (licence boundary, decision M1).

memlane never imports `basic_memory`. Basic Memory is AGPL-3.0; it runs in its own
`uv tool` environment and memlane talks to its `bm` command. Each `bm` call costs about
4 seconds (P0 trial), so nothing on a hot path (hooks, brief) calls it.

Two Basic Memory config folders (P0 C4, owner decision of 10 Dec 2026), both in memlane's
state folder, so Basic Memory never writes to `~/.basic-memory` or creates a project in `~/`:

    <state>/bm/cloud/   BASIC_MEMORY_CONFIG_DIR for the MCP server Claude Code sees; knows only `memory`
    <state>/bm/local/   for local-model use; knows only `memory-local`
    <state>/bm/home/    BASIC_MEMORY_HOME (Basic Memory's default project lands here, not in ~/)

The Claude-facing server is also locked with `BASIC_MEMORY_MCP_PROJECT=memory`. Its database
never indexed `memory-local`, so the lock is not the only thing standing between Claude and
local notes. It is still a guardrail, not a sandbox: a shell or file read bypasses any MCP
lock (see SECURITY.md).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config
from .paths import PROJECT_CLOUD, PROJECT_LOCAL

SUPPORTED_SERIES = (1, 1)
SUPPORTED_BM = ">=1.1,<1.2"
INSTALL_SPEC = f"basic-memory{SUPPORTED_BM}"
INSTALL_CMD = ["uv", "tool", "install", INSTALL_SPEC]
INSTALL_NOTE = (
    "Basic Memory is licensed AGPL-3.0-or-later. memlane runs it as a separate program\n"
    "and never imports it. The install takes about 376 MB, and its first search downloads\n"
    "a 67 MB embedding model from Hugging Face."
)

# CLI names of Basic Memory 1.1 (P0 C1). There is no `bm sync`; files written by another
# program are re-indexed with `bm project index <name>`.
TOOL = ["tool"]  # bm tool search|read|write|edit|delete|recent|list|find|context [--json]
INDEX = ["project", "index"]

Runner = Callable[[list[str], Mapping[str, str]], "Result"]


@dataclass(frozen=True)
class Result:
    code: int
    out: str


def run(argv: list[str], env: Mapping[str, str]) -> Result:
    """The default runner: no shell, a timeout, output captured."""
    try:
        done = subprocess.run(  # noqa: S603 - argv is built by memlane, never from note text
            argv, env=dict(env), capture_output=True, text=True, timeout=300, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Result(127, f"{type(exc).__name__}: {exc}")
    return Result(done.returncode, (done.stdout or "") + (done.stderr or ""))


def find_bm(cfg: Config, env: Mapping[str, str] | None = None) -> str | None:
    """The absolute path of `bm` (P0: PATH inheritance in a plugin's MCP server is undocumented)."""
    env = os.environ if env is None else env
    for candidate in (cfg.bm_path, env.get("MEMLANE_BM", "")):
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    found = shutil.which("bm", path=env.get("PATH"))
    if found:
        return str(Path(found).resolve())
    fallback = Path(env.get("HOME") or Path.home()) / ".local" / "bin" / "bm"
    return str(fallback) if fallback.is_file() else None


def cloud_dir(cfg: Config) -> Path:
    return cfg.state_dir / "bm" / "cloud"


def local_dir(cfg: Config) -> Path:
    return cfg.state_dir / "bm" / "local"


def home_dir(cfg: Config) -> Path:
    return cfg.state_dir / "bm" / "home"


def fastembed_dir(cfg: Config) -> Path:
    return (cfg.cache_dir or cfg.state_dir) / "fastembed"


def config_dir_for(cfg: Config, project: str) -> Path:
    if project not in (PROJECT_CLOUD, PROJECT_LOCAL):
        raise ValueError(f"unknown project {project!r}")
    return cloud_dir(cfg) if project == PROJECT_CLOUD else local_dir(cfg)


def project_folder(cfg: Config, project: str) -> Path:
    return cfg.cloud_project if project == PROJECT_CLOUD else cfg.local_project


def env_for(cfg: Config, project: str, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a `bm` process that knows only `project`."""
    env = dict(os.environ if base is None else base)
    env["BASIC_MEMORY_CONFIG_DIR"] = str(config_dir_for(cfg, project))
    env["BASIC_MEMORY_HOME"] = str(home_dir(cfg))
    env["BASIC_MEMORY_MCP_PROJECT"] = project
    if cfg.bm_search == "hybrid":
        env["FASTEMBED_CACHE_PATH"] = str(fastembed_dir(cfg))
    return env


def setup_steps(cfg: Config, bm: str, hybrid_search: bool = False) -> list[tuple[list[str], str]]:
    """(argv, project) for `init --with basic-memory`. Each project gets its own config folder.

    P0 C3, owner decision: text search by default in both config folders (~230 MB per session
    instead of ~430 MB, no semantic hits); hybrid when `--hybrid-search` or
    `[basic_memory] search = "hybrid"`. [unverified] P0 tested the per-call mode, not this
    setting; `doctor --bm` shows the value Basic Memory reports.
    """
    search = "hybrid" if hybrid_search or cfg.bm_search == "hybrid" else "text"
    steps: list[tuple[list[str], str]] = []
    for project in (PROJECT_CLOUD, PROJECT_LOCAL):
        steps += [
            ([bm, "project", "add", project, str(project_folder(cfg, project))], project),
            ([bm, "config", "set", "auto_update", "false"], project),
            ([bm, "config", "set", "cloud_promo_opt_out", "true"], project),
            ([bm, "config", "set", "default_search_type", search], project),
        ]
    return steps


def reindex_argv(bm: str, project: str, rebuild: bool = False) -> list[str]:
    # `bm reindex` rebuilds the database of the config folder it runs in, which knows one project.
    return [bm, "reindex"] if rebuild else [bm, *INDEX, project]


def version(bm: str, runner: Runner = run) -> str:
    result = runner([bm, "--version"], dict(os.environ))
    return result.out.strip().splitlines()[-1] if result.code == 0 and result.out.strip() else ""


def supported(ver: str) -> bool:
    parts = [p for p in ver.replace("v", " ").split() if p[:1].isdigit()]
    if not parts:
        return False
    nums = parts[-1].split(".")
    return len(nums) >= 2 and (nums[0], nums[1]) == tuple(str(n) for n in SUPPORTED_SERIES)


def _projects(data: Any) -> dict[str, str] | None:
    """`projects` of a Basic Memory config.json as {name: path}; values are a path or {"path": ...}."""
    raw = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for name, value in raw.items():
        path = value.get("path") if isinstance(value, dict) else value
        if not isinstance(path, str):
            return None
        out[str(name)] = path
    return out


def _same(a: str | Path, b: Path) -> bool:
    try:
        return Path(a).expanduser().resolve() == b.resolve()
    except (OSError, RuntimeError):
        return False


def _under(a: str | Path, root: Path) -> bool:
    try:
        Path(a).expanduser().resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def check_config_dir(cfg: Config, project: str) -> str | None:
    """Why the config folder of `project` is unsafe to serve, or None when it is sound.

    Design section 2.1: the folder's config.json lists exactly `project`, at the store's folder
    for it; Basic Memory's own `main` is allowed only inside home_dir(). A missing config.json is
    refused too, because Basic Memory would write a fresh one.
    """
    folder = config_dir_for(cfg, project)
    path = folder / "config.json"
    try:
        projects = _projects(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return f"{path} is missing; run `memlane init --with basic-memory` again"
    except (OSError, ValueError) as exc:
        return f"cannot read {path}: {type(exc).__name__}"
    if projects is None:
        return f"{path} has no readable `projects` table"
    if project not in projects:
        return f"{path} does not list the `{project}` project"
    if not _same(projects[project], project_folder(cfg, project)):
        return f"{path}: `{project}` points somewhere other than {project_folder(cfg, project)}"
    for name, where in projects.items():
        if name == project:
            continue
        if name == "main" and _under(where, home_dir(cfg)):
            continue
        return f"{path} lists `{name}` as well; this server may know only `{project}`"
    return None


def mcp_spec(cfg: Config, project: str = PROJECT_CLOUD) -> dict[str, Any]:
    """How to start the locked server for `project`.

    {"argv", "env"} when it may start; {"argv": None, "reason", "fatal"} when not. `fatal` is
    False when Basic Memory is simply not installed or not set up (the plugin then serves no
    tools, quietly), True when a config folder exists but fails a check (the plugin exits
    non-zero so the failure shows in /mcp: fail closed).
    """
    exe = find_bm(cfg)
    if exe is None:
        return {
            "argv": None,
            "fatal": False,
            "reason": "Basic Memory is not installed, so the memory tools are off. "
            f"To add them: {' '.join(INSTALL_CMD)} && memlane init --with basic-memory",
        }
    if not config_dir_for(cfg, project).is_dir():
        return {
            "argv": None,
            "fatal": False,
            "reason": "Basic Memory is not set up for memlane yet: run `memlane init --with basic-memory`",
        }
    problem = check_config_dir(cfg, project)
    if problem:
        return {"argv": None, "fatal": True, "reason": f"refusing to start Basic Memory: {problem}"}
    return {"argv": [exe, "mcp"], "env": env_for(cfg, project, base={})}


def exec_mcp(cfg: Config, project: str = PROJECT_CLOUD) -> int:
    """`memlane mcp`: replace this process with the locked `bm mcp` server for `project`."""
    spec = mcp_spec(cfg, project)
    if not spec["argv"]:
        print(f"memlane: {spec['reason']}", file=sys.stderr)
        return 1
    env = dict(os.environ)
    env.update(spec["env"])
    os.execve(spec["argv"][0], spec["argv"], env)  # noqa: S606 - absolute path, fixed argv


def reindex(cfg: Config, projects: list[str], rebuild: bool = False, runner: Runner = run) -> int:
    """`memlane reindex`: `bm project index <name>` with each project's own config folder."""
    exe = find_bm(cfg)
    if exe is None:
        print("memlane: Basic Memory is not installed; nothing to re-index", file=sys.stderr)
        return 1
    worst = 0
    for project in projects:
        problem = check_config_dir(cfg, project)
        if problem:
            print(f"memlane: {project}: skipped, {problem}", file=sys.stderr)
            worst = 1
            continue
        result = runner(reindex_argv(exe, project, rebuild), env_for(cfg, project))
        print(f"{project}: {'re-indexed' if result.code == 0 else f'failed ({result.code})'}")
        if result.code != 0:
            print(result.out.strip()[-2000:], file=sys.stderr)
            worst = 1
    return worst
