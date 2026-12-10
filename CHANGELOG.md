# Changelog

## 0.3.0 (unreleased)

The observer. There is no 0.2.0 yet: that number is kept for `migrate --apply`, which waits for the
owner's approval of a real migration plan, so this release follows 0.1.0 directly.

- `memlane observe --mark` (SessionEnd hook) records a finished session; `memlane observe --pending`
  (SessionStart hook, detached) summarises at most 3 pending sessions, oldest first, into
  `history/<slug>/<date>-<session>.md` with a local model. Input is context-handoff's newest summary
  and note tail only, scanned before sending; answers must match `prompts/observe.v1.schema.json`
  and at most 3,000 characters, and are scanned before writing.
- Proposed facts go to `<state>/review/queue.jsonl`, not the store.
- Markers are capped at 30 days and 50; when the model is unreachable they wait for the next start.
- `[model]` config with two profiles, `openai` and `llm-harness`. Paid API hosts and other machines
  are refused; requests ignore proxies and redirects; the llm-harness profile checks
  `/route/explain` and the answering backend and fails closed. `MEMLANE_MODEL_URL` and
  `MEMLANE_MODEL` override it.
- `memlane init --model` finds Ollama, LM Studio, llama.cpp and llm-harness on their usual ports and
  writes the one you pick.
- `memlane doctor` reports the observer: why it is off, the model, pending sessions, drops, skips and
  the queue.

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
