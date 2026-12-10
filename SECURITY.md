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

## Network

memlane itself sends nothing over the network. Installing Basic Memory downloads about 376 MB of
packages. Its hybrid search, which is off by default, downloads a 67 MB embedding model from Hugging
Face on first use.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository (the Security tab, "Report a
vulnerability"). Do not open a public issue, and never include real facts, notes or secrets in a
report: describe the problem with made-up data.

## Supported versions

The latest 0.x release.
