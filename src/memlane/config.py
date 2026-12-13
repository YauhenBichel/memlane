"""config.toml: the store's place, the briefing budget, extra scan rules, the model, integrations."""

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


MODEL_PROFILES = ("openai", "llm-harness")


@dataclass(frozen=True)
class ModelConfig:
    """`[model]`: the OpenAI-compatible server the observer uses (design 10.4). No default model."""

    profile: str = "openai"
    url: str = ""
    name: str = ""
    trusted_remote: bool = False
    timeout_s: float = 30.0

    @property
    def configured(self) -> bool:
        # The llm-harness profile names its own model (llm-harness/local-only).
        return bool(self.url) and (bool(self.name) or self.profile == "llm-harness")


@dataclass(frozen=True)
class ObserveConfig:
    """`[observe]`: where context-handoff keeps its session notes, and the marker caps (design 7.2)."""

    handoff_dir: Path | None = None
    max_per_run: int = 3
    max_age_days: int = 30
    max_markers: int = 50


RECALL_LINE_CHARS = 200
RECALL_LINE_MIN, RECALL_LINE_MAX = 80, 2000


@dataclass(frozen=True)
class RecallConfig:
    """`[recall]`: the snapshots llm-harness reads (design 8.1).

    On by default: they also feed its MEM-LOCAL guard.
    """

    snapshots: bool = True
    dir: Path | None = None  # default <state>/recall; set it when llm-harness has HARNESS_MEMORY_DIR
    # Each cloud fact is one line of at most this many characters (title, first sentence, note
    # name), so at least tier_chars // line_chars of them fit in one llm-harness tier.
    line_chars: int = RECALL_LINE_CHARS


# llm-harness's default per-tier recall budget (src/recall.ts DEFAULT_TIER_CHARS).
HARNESS_TIER_CHARS = 2000
METRICS_MAX_BYTES = 2_000_000
HOPS_URL = "http://127.0.0.1:11602"


@dataclass(frozen=True)
class MetricsConfig:
    """`[metrics]`: the local metrics log `<state>/metrics.jsonl` and `memlane stats` (row 161).

    Counts and durations only; see SECURITY.md for every field. `tier_chars` is the budget
    llm-harness cuts each recall tier to: HARNESS_MEMORY_TIER_CHARS when set in memlane's
    environment, else this setting, else llm-harness's default."""

    enabled: bool = True
    max_bytes: int = METRICS_MAX_BYTES  # then metrics.jsonl becomes metrics.jsonl.1 (one generation)
    tier_chars: int = HARNESS_TIER_CHARS
    hops_url: str = HOPS_URL  # llm-hops on this machine, read only by `memlane stats`; "" turns it off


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
    model: ModelConfig = field(default_factory=ModelConfig)
    observe: ObserveConfig = field(default_factory=ObserveConfig)
    recall: RecallConfig = field(default_factory=RecallConfig)
    metrics: MetricsConfig = field(default_factory=MetricsConfig)

    @property
    def metrics_file(self) -> Path:
        return self.state_dir / "metrics.jsonl"

    @property
    def recall_dir(self) -> Path:
        return self.recall.dir or self.state_dir / "recall"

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


def _model(raw: Mapping[str, Any], env: Mapping[str, str]) -> ModelConfig:
    if not isinstance(raw, Mapping):
        raise ConfigError("[model] must be a table")
    profile = str(raw.get("profile", "openai"))
    if profile not in MODEL_PROFILES:
        raise ConfigError('[model] profile must be "openai" or "llm-harness"')
    trusted = raw.get("trusted_remote", False)
    if not isinstance(trusted, bool):
        raise ConfigError("[model] trusted_remote must be true or false")
    timeout = raw.get("timeout_s", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 600:
        raise ConfigError("[model] timeout_s must be a number of seconds between 0 and 600")
    return ModelConfig(
        profile=profile,
        url=str(env.get("MEMLANE_MODEL_URL") or raw.get("url") or "").strip(),
        name=str(env.get("MEMLANE_MODEL") or raw.get("name") or "").strip(),
        trusted_remote=trusted,
        timeout_s=float(timeout),
    )


def _positive(raw: Mapping[str, Any], name: str, default: int) -> int:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"[observe] {name} must be a positive integer")
    return value


def _observe(raw: Mapping[str, Any], env: Mapping[str, str]) -> ObserveConfig:
    if not isinstance(raw, Mapping):
        raise ConfigError("[observe] must be a table")
    handoff = str(raw.get("handoff_dir") or "")
    return ObserveConfig(
        handoff_dir=(
            paths.expand(handoff, env)
            if handoff
            else paths.home(env) / ".claude" / "context-handoff" / "sessions"
        ),
        max_per_run=_positive(raw, "max_per_run", 3),
        max_age_days=_positive(raw, "max_age_days", 30),
        max_markers=_positive(raw, "max_markers", 50),
    )


def _recall(raw: Mapping[str, Any], env: Mapping[str, str]) -> RecallConfig:
    if not isinstance(raw, Mapping):
        raise ConfigError("[recall] must be a table")
    snapshots = raw.get("snapshots", True)
    if not isinstance(snapshots, bool):
        raise ConfigError("[recall] snapshots must be true or false")
    folder = str(raw.get("dir") or "").strip()
    line_chars = raw.get("line_chars", RECALL_LINE_CHARS)
    if (
        isinstance(line_chars, bool)
        or not isinstance(line_chars, int)
        or not RECALL_LINE_MIN <= line_chars <= RECALL_LINE_MAX
    ):
        raise ConfigError(
            f"[recall] line_chars must be an integer from {RECALL_LINE_MIN} to {RECALL_LINE_MAX}"
        )
    return RecallConfig(
        snapshots=snapshots,
        dir=paths.expand(folder, env) if folder else None,
        line_chars=line_chars,
    )


def _harness_tier_chars(value: str | None) -> int | None:
    """HARNESS_MEMORY_TIER_CHARS as llm-harness reads it: a positive integer, else unset."""
    try:
        n = int(str(value).strip())
    except ValueError:
        return None
    return n if n > 0 else None


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _metrics(raw: Mapping[str, Any], env: Mapping[str, str]) -> MetricsConfig:
    if not isinstance(raw, Mapping):
        raise ConfigError("[metrics] must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("[metrics] enabled must be true or false")
    if str(env.get("MEMLANE_METRICS", "")).strip().lower() in ("0", "off", "false", "no"):
        enabled = False
    max_bytes = raw.get("max_bytes", METRICS_MAX_BYTES)
    if not _int(max_bytes) or not 10_000 <= max_bytes <= 100_000_000:
        raise ConfigError("[metrics] max_bytes must be an integer between 10000 and 100000000")
    tier = raw.get("tier_chars", HARNESS_TIER_CHARS)
    if isinstance(tier, bool) or not isinstance(tier, int) or tier < 1:
        raise ConfigError("[metrics] tier_chars must be a positive integer")
    hops = raw.get("hops_url", HOPS_URL)
    if not isinstance(hops, str):
        raise ConfigError("[metrics] hops_url must be a string")
    return MetricsConfig(
        enabled=enabled,
        max_bytes=max_bytes,
        tier_chars=_harness_tier_chars(env.get("HARNESS_MEMORY_TIER_CHARS")) or tier,
        hops_url=hops.strip(),
    )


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
        model=_model(raw.get("model") or {}, env),
        observe=_observe(raw.get("observe") or {}, env),
        recall=_recall(raw.get("recall") or {}, env),
        metrics=_metrics(raw.get("metrics") or {}, env),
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

[observe]
# The observer summarises finished sessions from context-handoff's notes into history/ (local model only).
# handoff_dir = "~/.claude/context-handoff/sessions"
max_per_run = 3
max_age_days = 30     # older pending sessions are dropped
max_markers = 50      # and so are the oldest beyond this many

[recall]
# Snapshots for llm-harness (<state>/recall/<scope>.json, mode 0600): recall for OpenAI-compatible
# clients and the fingerprints of local facts its MEM-LOCAL guard checks. Nothing is sent anywhere.
snapshots = true
# dir = ""            # set to llm-harness's HARNESS_MEMORY_DIR if you changed it
# line_chars = 200    # each cloud fact is one line of at most this many characters (80 to 2000)

[metrics]
# <state>/metrics.jsonl (0600): one line per command with its time, duration, exit status and counts.
# Never a fact's text, a title, a note path or a folder path. Read it with `memlane stats`.
enabled = true
# max_bytes = 2000000   # then it moves to metrics.jsonl.1 (one old file is kept)
# tier_chars = 2000     # llm-harness's HARNESS_MEMORY_TIER_CHARS, if you changed it
# hops_url = "http://127.0.0.1:11602"   # llm-hops on this machine, for `memlane stats`; "" for off

# The observer's model: any OpenAI-compatible server on this machine. No default; nothing is downloaded.
# `memlane init --model` looks for Ollama, LM Studio, llama.cpp and llm-harness on their usual ports.
# Paid API hosts are always refused, and any host that is not this machine unless trusted_remote = true.
# A proxy on this machine that forwards to a cloud API cannot be detected: do not point memlane at one.
# [model]
# profile = "openai"            # or "llm-harness" (model llm-harness/local-only, a locked local route)
# url = "http://127.0.0.1:11434/v1"
# name = "qwen3:8b"
# trusted_remote = false
# timeout_s = 30
'''
