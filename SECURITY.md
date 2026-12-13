# Security

## What memlane shows to a model

memlane keeps your facts as Markdown files in a local store with two folders, `memory/` and
`memory-local/`. Only notes in `memory/` whose frontmatter says exactly `sensitivity: cloud` may be
shown to a cloud model such as Claude. memlane never shows a note from `memory-local/` to a cloud model.

The SessionStart briefing reads only `memory/global/` and `memory/projects/<slug>/`, and only notes
that say exactly `sensitivity: cloud`. A missing value, or any other value, counts as local. The
briefing is capped at 6,000 characters and never calls Basic Memory.

## Scanning and quarantine

The briefing scans every note changed since the last briefing with the vendored privacy rules
(derived from llm-harness) and detect-secrets. A note with a hit is moved to quarantine under
`$XDG_STATE_HOME/memlane/quarantine/` and is not briefed. The store's git repositories get a
pre-commit hook that runs the same scan and fails closed. `memlane scan` and `memlane doctor` print
paths, line numbers and rule ids, never the matched text.

## Basic Memory, the optional add-on

Basic Memory is licensed AGPL-3.0. memlane runs it as a separate program and never imports it.
Each store folder gets its own Basic Memory config folder and database, so the database the
Claude-facing server opens has never indexed a local note:

| Config folder | Knows only |
| --- | --- |
| `$XDG_STATE_HOME/memlane/bm/cloud/` | `memory` |
| `$XDG_STATE_HOME/memlane/bm/local/` | `memory-local` |

The plugin starts the Claude-facing MCP server through `memlane mcp`. It checks that the cloud
config folder lists only `memory` (plus Basic Memory's own empty `main` under `bm/home/`) and that
`memory` points at your store. If a check fails it refuses to start and exits 1, so `/mcp` shows the
server as failed: **fail closed**. It also sets `BASIC_MEMORY_MCP_PROJECT=memory`, and the plugin's
`.mcp.json` sets it as well.

When Basic Memory is not installed or not set up for memlane, the plugin's server answers with no
tools, so a fresh install stays quiet.

## What the lock is and is not

The project lock is a guardrail, not a sandbox. Claude Code can still read files with its Read tool,
or run `bm` in a shell with another config, and both bypass any MCP lock. memlane never edits your
Claude Code settings. If you want a harder boundary, add deny rules yourself, for example in
`~/.claude/settings.json`:

```json
{
  "permissions": {
    "deny": [
      "Bash(bm:*)",
      "Read(~/memlane/memory-local/**)",
      "Read(~/.local/state/memlane/bm/local/**)"
    ]
  }
}
```

Adjust the paths if your store (`memlane paths` prints it) or `XDG_STATE_HOME` is elsewhere.

## Other clients: Cursor, Codex, Claude Desktop

`memlane mcp-config cursor|codex|claude-desktop` prints an MCP entry and edits nothing: you paste it
yourself. The entry always starts `memlane mcp --project memory`, with the same checks as above, so
these clients only ever reach the cloud-safe notes; there is no option to serve `memory-local`,
because these clients send what they read to their own cloud models. The entry carries memlane's
folder variables (paths only) and `BASIC_MEMORY_MCP_PROJECT=memory`, never a key or a token.

Here too the lock is a guardrail, not a boundary. Cursor's and Codex's agents can read files and run
commands in a shell, which bypasses any MCP lock. memlane cannot add deny rules to these clients; if
you want a harder boundary, use their own controls (Cursor's ignore files, Codex's sandbox and
approval settings) to keep them out of `memory-local/` and `$XDG_STATE_HOME/memlane/bm/local/`.

`memlane brief` prints the briefing for you to paste (or `--format json` for a script). It holds the
same cloud-safe facts as Claude Code's briefing. Do not write it into a file that is committed, such
as `.cursor/rules` or `AGENTS.md`.

## The observer's model

The observer (0.3.0, optional) is the only part of memlane that sends text to a model. These rules
hold in code and in tests:

- There is no default model and nothing is downloaded. Without a `[model]` table the observer does
  nothing.
- Paid API hosts (OpenAI, Anthropic, Google, Mistral, Groq, OpenRouter, Azure, Bedrock and others) are
  refused before any request. So is any host that is not this machine, unless `trusted_remote = true`
  names your own server. URLs with credentials, odd schemes or bad ports are refused too.
- Requests ignore `HTTP_PROXY` and friends and never follow redirects.
- With the `llm-harness` profile, memlane asks `/route/explain` first with a neutral probe and sends a
  session only when the answer says the backend is local, the route is locked and the caller lock
  matched. Every answer must also carry `x-harness-backend: local`; any other answer is discarded.
  Requests send `x-yllm-memory: off`.
- Only context-handoff's newest summary and the end of its session note are read, never the
  transcript or the prompt log. That text is scanned before it is sent; a hit skips the session.
  The model's answer is scanned before anything is written.
- Proposed facts go to a review queue under the state folder, never straight into the store. Facts
  from local-agent sessions, or without `sensitivity: cloud`, are queued as local.
- Logs and `doctor` show session ids, rule ids and reasons, never session text.

memlane cannot tell when a server on this machine is a proxy that forwards to a cloud API (LiteLLM, a
router). Do not point `[model]` at one.

## The review

`memlane review` (0.4.0) uses the same model rules as the observer, and adds:

- Local facts are sent only with the `llm-harness` profile, after `/route/explain` says the route is
  local and locked. With any other profile only cloud facts are sent.
- A fact whose scan finds something is never sent, and neither is one longer than 6,000 characters.
  Text the model proposes is scanned before it is written; a hit drops the proposal.
- `review show` and `propose --no-model` never print a local fact's text unless you pass
  `--include-local` to `show`. The review files under the state folder do hold that text, so they
  are written with mode 600; keep them private.
- `apply` checks each note's SHA-256 against the one recorded at proposal time and skips a note that
  changed. Deleted and merged-away notes are quarantined, not removed. `rescope` only moves a fact to
  global or to the project it came from.

## The migration

`memlane migrate --apply` (0.5.0) sends nothing to any model. It opens the source files for reading
only and hashes each one again before use, so a file that changed since the plan is skipped. Every
note is scanned before it is written, refused facts are never written, a merge group with a local
fact stays local, and an existing different note is never overwritten. Its output names local facts
by entry number only. The plan files hold your facts; keep them private.

## The recall snapshots

The snapshots for llm-harness (0.6.0, `<state>/recall/*.json`) hold the text of your cloud and your
local facts in plain text on this machine, like the store itself. memlane sends them nowhere. They
are mode 0600 in a 0700 folder and written by temp file and rename; llm-harness refuses a snapshot
that others can write or that another user owns, and `doctor` reports both. Cloud facts the scan
flags are left out. The fingerprints are truncated SHA-256 hashes of 8-word runs of local facts, so
llm-harness can keep a request that quotes one away from cloud models; they do not hide a short or
guessable fact, and a local fact under 8 words has none. Set `[recall] snapshots = false` to write
none.

## The metrics log

`<state>/metrics.jsonl` (1.1.0) holds one line per recorded command: when, which command, how long,
the exit status, a one-word status, and counts per scope slug. It never holds a fact's text, a
title, a note path, a folder path (including the real folders `scopes.toml` maps to slugs), a
session id, a model name or a secret. Before a line is written every key must match
`[a-z][a-z0-9_]{0,47}`, every value must be a number, every scope must be a valid slug and the
status a short word; anything else is dropped. The README lists every field. A test runs every
recorded command over a store whose titles, texts, paths and session ids carry a canary and checks
that the canary never reaches the file.

The file is mode 0600 in a 0700 folder, opened with `O_NOFOLLOW` (a symlink is refused) and checked
to be a regular file of this user. It rotates to one older file at `[metrics] max_bytes`. Slugs and
counts still say something: which projects you worked on, when, and how big their memory is. Set
`[metrics] enabled = false` (or `MEMLANE_METRICS=0`) to record nothing, and delete
`metrics.jsonl*` to forget it.

## Network

Apart from the observer's and the review's model above, and `memlane stats` asking llm-hops on this
machine (loopback addresses only; it sends the window's start and receives trace summaries; set
`[metrics] hops_url = ""` or pass `--no-hops` to skip it), memlane sends nothing over the network. Installing Basic Memory downloads about 376 MB of
packages. Its hybrid search, which is off by default, downloads a 67 MB embedding model from Hugging
Face on first use.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository (the Security tab, "Report a
vulnerability"). Do not open a public issue, and never include real facts, notes or secrets in a
report: describe the problem with made-up data.

## Supported versions

The latest 1.x release. Fixes are not backported to 0.x releases.
