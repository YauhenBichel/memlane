# memlane

One local fact store for your LLM sessions: a bounded briefing of your standing facts at every
session start, from any folder, with no secrets and nothing leaving your machine.

- Your facts are plain Markdown files in `~/memlane`, kept in git.
- Only notes you mark `sensitivity: cloud` can reach a cloud model. Private notes live in a separate
  folder that memlane never briefs and never serves to Claude.
- Every new Claude Code session gets a briefing of at most 6,000 characters: your global facts plus
  the facts of the project you are in.
- Notes are scanned for secrets and private data before they are briefed; a hit is quarantined.
- Search and write tools over MCP come from [Basic Memory](https://github.com/basicmachines-co/basic-memory),
  an optional add-on that memlane runs as a separate program, locked to your cloud-safe notes.

Status: 0.1.0, alpha. macOS and Linux, Python 3.10 to 3.13.

## Quick start (about 15 minutes)

```bash
uv tool install memlane          # or: pipx install memlane
memlane init                     # creates ~/memlane, its git repositories and the config
```

Write your first fact as `~/memlane/memory/global/preferred-test-runner.md`:

```markdown
---
title: Preferred test runner
type: preference
scope: global
sensitivity: cloud
pin: true
---
Run Python tests with `uv run pytest`.
```

Check what a session would see:

```bash
memlane brief                    # the briefing for the current folder
memlane doctor                   # paths, counts and problems
```

Then add the Claude Code plugin, which installs the SessionStart hook and the MCP server:

```text
/plugin marketplace add YauhenBichel/memlane
/plugin install memlane@memlane
```

Start a new session: the briefing arrives as context before your first prompt. If `memlane` is not
installed or the store does not exist, the hook prints nothing and exits 0.

Optional, for search and write tools over MCP:

```bash
memlane init --with basic-memory                  # asks before installing it (about 376 MB)
memlane init --with basic-memory --hybrid-search  # semantic search too (more RAM, 67 MB model)
```

## The store

```text
~/memlane/
  memory/                  # cloud-safe; its own git repository
    global/                # facts for every session
    projects/<slug>/       # facts for one project
  memory-local/            # private; never briefed, never served to Claude
```

A project's slug is the folder name of its git root (`~/code/api` gives `api`). Two roots with the
same name get the parent's name in front (`acme-api`). The slug `global` is reserved, so a repository
called `global` gets `global-repo`.

### Writing a fact

One fact per file. Frontmatter:

| Key | Values | Meaning |
| --- | --- | --- |
| `title` | text | Shown in the briefing and its index |
| `sensitivity` | `cloud` | Required to be briefed. Missing or anything else counts as local |
| `scope` | `global`, `project:<slug>` | Optional; the folder already says it |
| `type` | `rule`, `preference`, `fact`, `reference`, `session` | Orders the briefing; rules first |
| `pin` | `true` | Pinned facts are briefed first |

Facts are briefed whole or not at all. Those that do not fit are listed by title in an index
("(N more)") so the model knows they exist. memlane 0.1.0 reads hand-written notes; from 0.2.0 it
also writes `title` and `permalink` itself.

## Configuration

`memlane paths` prints the folders it uses. They follow XDG:

| What | Where |
| --- | --- |
| Config | `$XDG_CONFIG_HOME/memlane/` (default `~/.config/memlane/`) |
| State (Basic Memory folders, quarantine, plans) | `$XDG_STATE_HOME/memlane/` (default `~/.local/state/memlane/`) |
| Cache (the embedding model, hybrid search only) | `$XDG_CACHE_HOME/memlane/` (default `~/.cache/memlane/`) |
| Store | `store` in `config.toml` (default `~/memlane`) |

`config.toml`, written by `memlane init`:

```toml
store = "/Users/you/memlane"

[brief]                 # characters per block; together at most 6000
global_chars = 2000
project_chars = 2500
index_chars = 1000
preamble_chars = 500

[scan]
detect_secrets = true   # beside the built-in privacy rules PRIV001 to PRIV007
# [[scan.rules]]        # your own rules
# id = "USR001"
# title = "Client name"
# patterns = ["(?i)\\bacme corp\\b"]

[basic_memory]
bm_path = ""            # empty means "bm" on PATH
search = "text"         # or "hybrid"

[llm_harness]
rules = ""              # optional path to llm-harness's ruleset; doctor warns on drift
```

`scopes.toml` (optional, same folder) overrides slugs:

```toml
[roots]                         # git root -> slug
"~/code/acme/api" = "acme-api"

[folders]                       # Claude Code auto-memory folder -> slug, used by migrate
"-Users-you-code-api" = "api"
```

## Basic Memory, locked to the cloud-safe notes

Basic Memory is AGPL-3.0, so memlane never imports it: it runs the `bm` program. Each store folder
gets its own Basic Memory config folder and database:

| Config folder | Project | Used by |
| --- | --- | --- |
| `~/.local/state/memlane/bm/cloud/` | `memory` | the plugin's MCP server, for Claude |
| `~/.local/state/memlane/bm/local/` | `memory-local` | local models and your own use |

The database Claude's server opens has never seen a private note.

```bash
memlane mcp                          # MCP server over memory/ (what the plugin runs)
memlane mcp --project memory-local   # for a local client, never for Claude
memlane mcp --print-cmd              # print the command and environment instead
memlane reindex                      # after editing notes outside Basic Memory
memlane reindex --project all --rebuild
```

Before it starts, `memlane mcp` checks that the config folder knows only its own project. If not, it
refuses and exits 1, and `/mcp` in Claude Code shows the server as failed.

**The lock is a guardrail, not a sandbox.** Claude Code can still read files directly or run `bm` in
a shell. If you want a harder boundary, add `permissions.deny` rules yourself; see
[SECURITY.md](SECURITY.md). memlane never edits your Claude Code settings.

## Other clients

The briefing is plain text (`memlane brief`), and the MCP server is a normal stdio server
(`memlane mcp --print-cmd` shows the command and environment).

- **Codex CLI**: add a `[mcp_servers.memlane]` table to `~/.codex/config.toml` with `command = "memlane"`
  and `args = ["mcp"]`.
- **Claude Desktop**: add the same command under `mcpServers` in
  `~/Library/Application Support/Claude/claude_desktop_config.json`.
- **Local models** (for example Ollama at `http://localhost:11434/v1/`): these may also use
  `memlane mcp --project memory-local`, because nothing leaves the machine.

## Moving Claude Code's auto-memory in

```bash
memlane migrate --plan
```

This reads `~/.claude/projects/*/memory/` and writes a plan to `~/.local/state/memlane/migrate/`:
which file goes to which scope, duplicates to merge, and files it refuses because the scan found
something. It changes nothing and never writes inside the source folder. The plan contains your
facts, so keep it private. Applying a plan comes in a later release.

Claude Code names these folders after the project's path. When that path no longer exists or is not
a git repository, the plan marks the folder's project facts `unscoped` (they would go to an inbox that
is never briefed). Map such folders to a slug under `[folders]` in `scopes.toml` and run the plan
again.

`user` and `feedback` facts become global unless the fact names its own project (its folder's slug,
case-insensitive, slugs of three characters or more): naming some other project does not keep a fact
in its folder's project. The same fact found in two or more folders is always global.

## Commands

| Command | What it does |
| --- | --- |
| `memlane init [--root DIR] [--with basic-memory] [--hybrid-search] [--yes]` | Create the store, its git repositories and config |
| `memlane doctor [--bm]` | Paths, counts, scan results, Basic Memory checks |
| `memlane brief [--hook] [--cwd DIR]` | The briefing for a folder |
| `memlane scan [--staged \| --all] [PATH ...]` | Secrets and private data: path, line and rule id only |
| `memlane migrate --plan [--source DIR] [--out DIR]` | Plan the move of Claude Code's auto-memory |
| `memlane mcp [--project P] [--print-cmd]` | Basic Memory's MCP server, locked to one project |
| `memlane reindex [--project P\|all] [--rebuild]` | Re-index Basic Memory |
| `memlane paths` | Config, state and store paths as JSON |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). This repository is public and handles private data, so every
test and example uses made-up data, and a privacy guard runs on every commit and in CI.

## Licence

MIT. Includes privacy rules derived from llm-harness (Apache-2.0); see [NOTICE](NOTICE).
Basic Memory is a separate program under AGPL-3.0 and is not distributed with memlane.
