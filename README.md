# memlane

One local, git-backed fact store for your LLM coding sessions: a bounded briefing at every session
start, secret-scanned, private notes never leave your machine. Claude Code, Cursor, Codex.

Facts you mark `sensitivity: cloud` are briefed to the cloud model you use (that is their job);
private notes stay on your machine.

![memlane demo: init, brief, a fact held back by the secret scanner, doctor, stats](docs/demo/demo.gif)

([Demo source](docs/demo/demo.tape), made-up facts in a throwaway home. [Benchmarks](docs/benchmarks.md).)

- Your facts are plain Markdown files in `~/memlane`, kept in git.
- Only notes you mark `sensitivity: cloud` can reach a cloud model. Private notes live in a separate
  folder that memlane never briefs and never serves to Claude.
- Every new Claude Code session gets a briefing of at most 6,000 characters: your global facts plus
  the facts of the project you are in.
- Notes are scanned for secrets and private data before they are briefed; a hit is quarantined.
- An optional observer summarises each finished session into a history note with a model on your
  own machine, and queues any new facts for your review instead of writing them.
- Search and write tools over MCP come from [Basic Memory](https://github.com/basicmachines-co/basic-memory),
  an optional add-on that memlane runs as a separate program, locked to your cloud-safe notes.

Status: 1.2.1. Claude Code, Cursor, Codex and Claude Desktop; macOS and Linux, Python 3.10 to 3.13.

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
| `pin` | `true` | Pinned facts are briefed first and ranked first for llm-harness |
| `description` | text | Optional one-line summary; the fact's line for llm-harness's cloud tiers |

Facts are briefed whole or not at all. Those that do not fit are listed by title in an index
("(N more)") so the model knows they exist. Notes memlane writes itself (the observer's history notes)
carry `title` and `permalink`; hand-written notes need neither.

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

[observe]
max_per_run = 3         # sessions summarised per run
max_age_days = 30       # older pending sessions are dropped
max_markers = 50        # and so are the oldest beyond this many

# [model]               # the observer's model; none by default, `memlane init --model` writes it
# profile = "openai"    # or "llm-harness"
# url = "http://127.0.0.1:11434/v1"
# name = "qwen3:8b"
# trusted_remote = false
# timeout_s = 30

[recall]
snapshots = true        # the snapshots llm-harness reads; false writes none
# dir = ""              # set it if llm-harness has HARNESS_MEMORY_DIR
# line_chars = 200      # each cloud fact's line, 80 to 2000; see "Recall for llm-harness"

[metrics]
enabled = true          # <state>/metrics.jsonl, counts only; see "Monitoring"
# max_bytes = 2000000   # then it moves to metrics.jsonl.1
# tier_chars = 2000     # llm-harness's HARNESS_MEMORY_TIER_CHARS, if you changed it
# hops_url = "http://127.0.0.1:11602"   # llm-hops on this machine; "" for off
```

`MEMLANE_MODEL_URL` and `MEMLANE_MODEL` override `url` and `name` for one run.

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

## Other clients: Cursor, Codex, Claude Desktop

memlane works without Claude Code and without any server of your own. In about 15 minutes, with
Cursor or Codex and (optionally) Ollama on your machine, you get search over your notes through MCP
and a briefing for each project.

```bash
# install uv first: https://docs.astral.sh/uv/getting-started/installation/
uv tool install memlane
memlane init --with basic-memory   # the store, the config, and Basic Memory for MCP search
memlane mcp-config cursor          # or: memlane mcp-config codex | claude-desktop
```

`memlane mcp-config` only prints. It never edits a client's config: the entry goes to stdout and a
note on where to paste it goes to stderr.

- **Cursor**: paste the `basic-memory` entry under `mcpServers` in `~/.cursor/mcp.json` (every
  project) or `.cursor/mcp.json` (one project), then turn the server on in Cursor's MCP settings.
- **Codex CLI**: append the `[mcp_servers.basic-memory]` table to `~/.codex/config.toml` (or
  `$CODEX_HOME/config.toml`). It sets `startup_timeout_sec = 30`, because Basic Memory takes a few
  seconds to start.
- **Claude Desktop** (macOS): paste the entry under `mcpServers` in
  `~/Library/Application Support/Claude/claude_desktop_config.json` and restart the app.

The entry names memlane by its full path and carries only the variables that move memlane's
folders, because desktop apps do not see your shell's environment. Run `memlane mcp-config` again
after you move memlane or its folders.

To check it: ask the client to search your memory for a word from one of your notes. It should find
the note in `memory/`; it must never find anything from `memory-local/`.

**Only the cloud-safe notes are served.** Cursor, Codex and Claude Desktop send what they read to
their cloud models, so the entry always serves the `memory` project, never `memory-local`. As with
Claude Code, this lock is a guardrail, not a sandbox: an agent that can read files or run a shell can
still open `memory-local/` directly. See [SECURITY.md](SECURITY.md).

### The briefing in other clients

These clients have no session-start hook, so you hand the briefing over yourself:

```bash
memlane brief --cwd .                    # plain text: paste it as the first message
codex "$(memlane brief --cwd .)"         # Codex: start a session with it
memlane brief --cwd . --format json      # for scripts and other tools' hooks
```

The JSON form (`"schema": "memlane-brief/1"`) holds the fenced `context` and each fact with its
title, type, scope and text; fence a fact's text yourself if you use it on its own.

Do not write the briefing into a repository's `.cursor/rules`, `AGENTS.md` or any other file that is
committed: it holds your private notes.

### Ollama (optional)

`memlane review propose` (and the observer, which needs Claude Code) can use a model on your own
machine, such as Ollama; nothing else in memlane calls a model:

```bash
ollama pull qwen2.5:7b-instruct          # any instruct model you like
memlane init --model                     # finds the model server on this machine
```

This does not change where Cursor or Codex send your prompts: their models stay theirs.

## The observer

The observer turns finished Claude Code sessions into short history notes. It needs the
context-handoff Claude Code plugin, whose session notes are
its only input, and a model on your machine. Without either it does nothing and says why in
`memlane doctor`.

1. When a session ends, a hook writes a small marker under `<state>/observe/pending/`.
2. At the next session start, a background run takes at most 3 pending sessions, oldest first. For
   each one it reads the newest context-handoff summary and the end of its note (never the
   transcript), scans that text, and sends it to the model only when the scan is clean.
3. The answer must be JSON in a fixed schema (`goal`, `done`, `decisions`, `open`, optional
   `relates_to` and `facts`), at most 3,000 characters. It is scanned again, then written to
   `memory/history/<slug>/<date>-<session>.md` (`memory-local/` for local-agent sessions). History
   notes are `type: session` and are never briefed.
4. Facts the model proposes are not written to the store. They are appended to
   `<state>/review/queue.jsonl` for you to accept or reject; a fact without `sensitivity: cloud`, or
   from a local-agent session, is queued as local.

When the model is unreachable the markers stay and the next session start tries again; markers older
than 30 days, or beyond 50, are dropped and counted in `doctor`. Sessions that were skipped (scan hit,
bad answer) are listed in `doctor` by rule id and reason, never by content. The observer does not
commit the store; commit `history/` yourself as you do your facts.

### Choosing the model

`memlane init --model` looks for Ollama, LM Studio, llama.cpp's server and llm-harness on their usual
ports on this machine, lists what it finds and writes the one you pick to `[model]`. Nothing is
downloaded and nothing is picked for you. Two profiles:

- `openai`: any OpenAI-compatible server. memlane refuses paid API hosts (OpenAI, Anthropic, Gemini,
  Groq, Azure, Bedrock and others) and any host that is not this machine, unless you set
  `trusted_remote = true` for your own server on your network.
- `llm-harness`: the model `llm-harness/local-only` with memory off. Before it sends a session, memlane
  asks llm-harness's `/route/explain` whether the route is local and locked, and it checks every
  answer came from the local backend. If either check fails it sends nothing.

memlane cannot see through a proxy on this machine that forwards to a cloud API (LiteLLM, a router):
do not point it at one.

## Reviewing stale facts

```bash
memlane review propose            # find candidates, ask the model, write a review
memlane review propose --no-model # just list the candidates and why; sends nothing
memlane review show               # the newest review, numbered
memlane review apply --accept 1,3 --reject 2
```

`propose` picks facts that look stale (not reviewed for a while and naming a version, date, port, path
or count), facts whose `source` file changed, `unscoped` inbox facts, very short local facts and pairs
of similar facts. It asks the observer's model what to do with them (keep, edit, merge, delete,
rescope) and adds the facts the observer queued. Nothing in the store changes until you `apply`.

`apply` changes only the proposals you accept and makes one git commit per store project it touched.
A note you edited after the proposal is skipped, not overwritten. Deleted and merged-away notes go to
quarantine under the state folder, not to the bin. Rejected proposals stay away for 90 days. Use
`--dry-run` to see what would change.

`show` hides the text of local facts unless you pass `--include-local`. Local facts are sent to a
model only with the `llm-harness` profile and a local, locked route; with the `openai` profile the
review covers cloud facts only.

## Recall for llm-harness

```bash
memlane recall --refresh          # rewrite every snapshot (scans first)
memlane recall                    # each snapshot's state and counts, never its text
```

llm-harness can add your facts to requests from
OpenAI-compatible clients. It never runs memlane: it reads snapshots memlane writes to
`~/.local/state/memlane/recall/<scope>.json`, one for `global` and one per project folder in the
store, each with the global facts first and then the project's. `brief` refreshes `global` and the
current project; `migrate --apply` and `review apply` refresh them all.

Each snapshot holds three tiers: reviewed cloud facts, all cloud facts, and local facts, which
llm-harness adds only to requests locked to the local model. It also holds fingerprints of every
8-word run of every local fact; llm-harness keeps any request that contains one on the local model.
A local fact under 8 words cannot be caught that way, and `doctor` counts them. Files are mode 0600;
nothing is sent anywhere. The format is in [docs/recall-snapshot.md](docs/recall-snapshot.md).

### Ranked and trimmed (1.2.0)

llm-harness adds at most `HARNESS_MEMORY_TIER_CHARS` (2,000 characters by default) of each tier, by
whole facts from the front. A whole fact can be 3 KB, so before 1.2.0 a tier often fitted one fact or
none. Now:

- each cloud fact is one line, `<title>: <summary> (note: <file name>)`, at most `[recall]
  line_chars` (200) characters. The summary is the note's `description:`, else its first sentence;
  the file name finds the full fact, which stays in the store and in the briefing. At 200 characters
  at least ten facts fit in each tier.
- every tier is ranked: pinned first, then the project's facts before the global ones, then those
  updated on a later day, then the shorter, then by path. Set `pin: true` on the facts that must
  reach the model.
- the local tier keeps whole facts, because its fingerprints are computed over them.

The scan still reads the whole fact, so a secret anywhere in it holds the fact back from both cloud
tiers. The snapshot format is unchanged (`schema` 1).

## Monitoring

```bash
memlane stats                     # the last 7 days
memlane stats --since 24h --format json
```

Each recorded command appends one line to `~/.local/state/memlane/metrics.jsonl` (mode 0600, folder
0700). The commands are `brief` (also as the SessionStart hook), `recall --refresh`,
`observe --mark` and `--pending`, `review propose`, `show` and `apply`, `migrate --plan`, `--apply`
and `--verify`, and `doctor`. `scan`, `stats`, `init`, `paths`, `mcp` and `recall` without
`--refresh` record nothing. A line holds only these fields:

| Field | What |
| --- | --- |
| `v`, `memlane` | the line's format (1) and memlane's version |
| `ts`, `cmd`, `ms`, `exit`, `status`, `hook` | when (UTC, to the second), which command, how long, its exit status, a one-word status like `ok`, `offline` or `skipped`, and whether it ran as a hook |
| `n` | counts: facts and characters briefed, notes quarantined; observer sessions `ok`, `skipped`, `failed`, `proposed` and `pending`; review `candidates`, `proposals`, `dropped`, `accepted`, `rejected`, `commits`; migrate's counts; doctor's `problems` and `warnings`; and the sizes `inbox`, `review_queue`, `review_open`, `observe_pending`, `observe_skipped`, `quarantined` |
| `refresh` | a recall refresh: `ms`, snapshots `written`, `unchanged`, `removed`, `errors`, facts `held_back` and `flagged` by the scan, scan-cache misses (`scanned`) and hits (`cached`) |
| `scopes` | per scope slug (`global`, `shop`): `ms`, `notes`, `held_back`, `error`, and for each tier (`cloud_reviewed`, `cloud`, `local`) its `_facts`, `_chars` and `_cut` (of the lines as written); `brief_facts`; doctor's `store_notes` |

Nothing else is written: no fact text, title, note path, folder path, session id or model name.
Every key must be a short lower-case name and every value a number, or it is dropped; a scope must
be a valid slug. `_cut` is how many of a tier's facts are past llm-harness's per-tier limit
(`HARNESS_MEMORY_TIER_CHARS`, 2000 characters by default), counted the way llm-harness cuts: whole
facts from the front, in UTF-16 units, stopping at the first that does not fit. Those facts never
reach the model. memlane reads `HARNESS_MEMORY_TIER_CHARS` from its own environment, which may not
be llm-harness's; set `[metrics] tier_chars` if you changed it there.

At `max_bytes` (2 MB) the file moves to `metrics.jsonl.1`, replacing the older one. Writes are not
locked: two commands rotating at the same moment can lose a line. A write that fails never fails the
command, and `doctor` warns when the file is missing or cannot be written. Turn it off with
`[metrics] enabled = false`, or for one run with `MEMLANE_METRICS=0`; delete the files to forget.
Recording costs under 3 ms per command on a 500-note store (`tools/bench_metrics.py`).

`memlane stats` prints p50 and p95 per command against the window before it, recall refresh times
per scope and the scan-cache hit rate, the latest tier counts (with `fit`, the facts that reach the
model), the observer's runs and queue, and a
"what to fix" list from fixed rules:

- `brief` p95 over 200 ms, or recall refresh p95 over 1000 ms;
- a tier with more than half of its facts cut off;
- observer runs that failed;
- the review queue grew by 5 or more in the window;
- facts the scan holds back, notes in quarantine, notes waiting in an inbox;
- any recorded command that failed.

If llm-hops runs on this machine (`hops_url`, loopback only, 0.4 s timeout; its token from
`LLM_HOPS_TOKEN`), `stats` also asks it how many llm-harness requests carried memory facts and
their p95; otherwise it says `unavailable`. `--no-hops` skips it.

## Moving Claude Code's auto-memory in

```bash
memlane migrate --plan
```

This reads `~/.claude/projects/*/memory/` and writes a plan to `~/.local/state/memlane/migrate/`:
which file goes to which scope, duplicates to merge, and files it refuses because the scan found
something. It changes nothing and never writes inside the source folder. The plan contains your
facts, so keep it private. Edit a fact's `scope` or `sensitivity` in the plan's `.json` if you want.

```bash
memlane migrate --apply ~/.local/state/memlane/migrate/plan-<date>.json --dry-run
memlane migrate --apply ~/.local/state/memlane/migrate/plan-<date>.json
memlane migrate --verify ~/.local/state/memlane/migrate/plan-<date>.json
```

`--apply` writes one note per fact into the store (`memory/` for cloud facts, `memory-local/` for
local ones) and makes one git commit per project. It only reads the source folder, so Claude Code's
own memory stays as it was. A source file that changed since the plan is skipped; plan again to pick
it up. It never overwrites a note: if a different file is already at a target, nothing is written.
Running it twice is safe. `--verify` checks the notes and the originals against the plan.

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
| `memlane init [--root DIR] [--with basic-memory] [--hybrid-search] [--model] [--yes]` | Create the store, its git repositories and config; `--model` picks the observer's model |
| `memlane doctor [--bm]` | Paths, counts, scan results, Basic Memory checks |
| `memlane brief [--hook \| --format text\|json] [--cwd DIR]` | The briefing for a folder; `--format json` for scripts |
| `memlane scan [--staged \| --all] [PATH ...]` | Secrets and private data: path, line and rule id only |
| `memlane migrate --plan [--source DIR] [--out DIR] \| --apply PLAN.json [--dry-run] \| --verify PLAN.json` | Plan, apply and verify the move of Claude Code's auto-memory |
| `memlane observe --mark \| --pending [--detach] [--max N]` | The observer: mark a finished session, or summarise pending ones |
| `memlane review propose [--no-model] \| show [--review R] [--include-local] \| apply [--accept N] [--reject N] [--dry-run]` | Stale-fact review: propose, show, apply with one commit |
| `memlane recall [--refresh] [--scope S]` | The recall snapshots llm-harness reads: status, or rewrite them |
| `memlane mcp [--project P] [--print-cmd]` | Basic Memory's MCP server, locked to one project |
| `memlane mcp-config cursor\|codex\|claude-desktop [--command PATH]` | Print the MCP entry for another client; edits nothing |
| `memlane reindex [--project P\|all] [--rebuild]` | Re-index Basic Memory |
| `memlane stats [--since 7d] [--format text\|json] [--no-hops]` | Latencies, counts and what to fix, from the local metrics log |
| `memlane bench [--facts N] [--repeat N] [--format text\|json]` | Time refresh and brief on a throwaway synthetic store ([docs/benchmarks.md](docs/benchmarks.md)); never reads yours |
| `memlane paths` | Config, state and store paths as JSON |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). This repository is public and handles private data, so every
test and example uses made-up data, and a privacy guard runs on every commit and in CI.

## Licence

MIT. Includes privacy rules derived from llm-harness (Apache-2.0); see [NOTICE](NOTICE).
Basic Memory is a separate program under AGPL-3.0 and is not distributed with memlane.
