# Changelog

## 0.1.0 (unreleased)

First release: the installable core.

- `memlane init`: the store (`memory/` and `memory-local/`, each a git repository with a pre-commit
  scan), `config.toml`, XDG paths. `--with basic-memory` sets up Basic Memory with one config folder
  and database per store folder; `--hybrid-search` opts into semantic search.
- `memlane brief`: the SessionStart briefing, at most 6,000 characters, only `sensitivity: cloud`
  notes from `memory/`, whole facts plus an index of the rest. Never calls Basic Memory.
- `memlane scan`: built-in privacy rules (derived from llm-harness) plus detect-secrets; prints path,
  line and rule id only. Changed notes with a hit are quarantined before a briefing.
- `memlane doctor`: paths, counts, scan results and Basic Memory checks, including a database canary.
- `memlane migrate --plan`: a read-only plan for moving Claude Code's auto-memory into the store.
- `memlane mcp` and `memlane reindex`: Basic Memory's MCP server locked to one project, failing closed.
- Claude Code plugin: a SessionStart hook and an MCP server, both through a launcher that stays quiet
  when memlane is not installed.
- CI on macOS and Linux for Python 3.10 to 3.13, PyPI Trusted Publishing, and a privacy guard on every
  commit and pull request.
