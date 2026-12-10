"""config.toml: the store's place, the briefing budget, extra scan rules, integrations."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on 3.10 in CI
    import tomli as tomllib  # type: ignore[import-not-found, no-redef, unused-ignore]

# The briefing can never be longer than this, whatever the config says: Claude Code turns hook
# output over 10,000 characters into a 2,000-character preview (design section 4).
HARD_CAP = 6000


@dataclass(frozen=True)
class BriefBudget:
    global_chars: int = 2000
    project_chars: int = 2500
    index_chars: int = 1000
    preamble_chars: int = 500

    @property
    def total(self) -> int:
        return self.global_chars + self.project_chars + self.index_chars + self.preamble_chars


@dataclass(frozen=True)
class Config:
    store: Path
    config_dir: Path
    state_dir: Path
    cache_dir: Path | None = None
    budget: BriefBudget = field(default_factory=BriefBudget)
    extra_rules: tuple[dict[str, Any], ...] = ()
    detect_secrets: bool = True
    bm_path: str = ""
    bm_search: str = "text"
    llm_harness_rules: str = ""
    claude_projects: Path | None = None
    scopes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def cloud_project(self) -> Path:
        return self.store / paths.PROJECT_CLOUD

    @property
    def local_project(self) -> Path:
        return self.store / paths.PROJECT_LOCAL


class ConfigError(Exception):
    pass


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            data: dict[str, Any] = tomllib.load(fh)
            return data
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc


def _budget(raw: Mapping[str, Any]) -> BriefBudget:
    defaults = BriefBudget()
    values = {}
    for name in ("global_chars", "project_chars", "index_chars", "preamble_chars"):
        value = raw.get(name, getattr(defaults, name))
        if not isinstance(value, int) or value < 0:
            raise ConfigError(f"[brief] {name} must be a non-negative integer")
        values[name] = value
    budget = BriefBudget(**values)
    if budget.total > HARD_CAP:
        raise ConfigError(f"[brief] budgets add up to {budget.total}; the cap is {HARD_CAP} characters")
    return budget


def _store(raw: Mapping[str, Any], env: Mapping[str, str]) -> Path:
    store_raw = env.get("MEMLANE_HOME") or raw.get("store") or ""
    return paths.expand(store_raw, env) if store_raw else paths.default_store(env)


def _claude_projects(raw: Mapping[str, Any], env: Mapping[str, str]) -> Path:
    projects = (raw.get("claude_code") or {}).get("projects_dir") or ""
    if not projects and env.get("CLAUDE_CONFIG_DIR"):
        projects = str(Path(env["CLAUDE_CONFIG_DIR"]) / "projects")
    return paths.expand(projects, env) if projects else paths.home(env) / ".claude" / "projects"


def _rules(scan: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    rules = scan.get("rules") or []
    if not isinstance(rules, list) or not all(isinstance(r, dict) and r.get("patterns") for r in rules):
        raise ConfigError("[[scan.rules]] entries need an id and a list of patterns")
    return tuple(rules)


def _bm_search(bm: Mapping[str, Any]) -> str:
    search = str(bm.get("search", "text"))
    if search not in ("text", "hybrid"):
        raise ConfigError('[basic_memory] search must be "text" or "hybrid"')
    return search


def load(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    cdir = paths.config_dir(env)
    raw = _read_toml(cdir / "config.toml")
    scan = raw.get("scan") or {}
    bm = raw.get("basic_memory") or {}
    harness_rules = env.get("MEMLANE_LLM_HARNESS_RULES") or (raw.get("llm_harness") or {}).get("rules", "")
    return Config(
        store=_store(raw, env),
        config_dir=cdir,
        state_dir=paths.state_dir(env),
        cache_dir=paths.cache_dir(env),
        budget=_budget(raw.get("brief") or {}),
        extra_rules=_rules(scan),
        detect_secrets=bool(scan.get("detect_secrets", True)),
        bm_path=str(bm.get("bm_path", "")),
        bm_search=_bm_search(bm),
        llm_harness_rules=str(harness_rules),
        claude_projects=_claude_projects(raw, env),
        scopes=_read_toml(cdir / "scopes.toml"),
    )


def render_default(store: Path, search: str = "text") -> str:
    return f'''# memlane configuration. Docs: https://github.com/YauhenBichel/memlane#configuration
store = "{store}"

[brief]
# Characters per block of the SessionStart briefing. They may not add up to more than {HARD_CAP}.
global_chars = 2000
project_chars = 2500
index_chars = 1000
preamble_chars = 500

[scan]
# detect-secrets runs beside the built-in privacy rules (PRIV001 to PRIV007).
detect_secrets = true
# Your own rules, e.g. a client's name that must never be stored:
# [[scan.rules]]
# id = "USR001"
# title = "Client name"
# patterns = ["(?i)\\\\bacme corp\\\\b"]

[basic_memory]
# Optional. Empty means "bm" on PATH.
bm_path = ""
# "text" (default, about 230 MB per session) or "hybrid" (semantic hits too, about 430 MB and a
# 67 MB model download). Applied by `memlane init --with basic-memory`.
search = "{search}"

[llm_harness]
# Optional. A path to llm-harness's rules/ruleset.v1.json; doctor warns when its privacy rules differ.
rules = ""
'''
