# The clean-account test (1.0.0 acceptance)

The test design 12 sets for 1.0.0: a new user on Linux, with Cursor or Codex and Ollama, and no
Claude Code and no server of their own, gets search over MCP and a briefing in under 15 minutes by
following the README. CI cannot do this, so it is run by hand. `tools/clean_account_check.py` checks
the parts a script can check; you check the client itself.

Use made-up notes only. Never run this in an account that holds real facts: the script refuses a
store with notes it did not write, but the account is the real safeguard.

## 1. A new account

```bash
sudo useradd --create-home --shell /bin/bash memlane-check
sudo passwd memlane-check
```

Log in as `memlane-check` in a desktop session (Cursor is a desktop app) or over SSH (Codex). Check
that nothing from your own account is there: no `~/.claude`, no `~/memlane`, no `~/.config/memlane`.

## 2. The client and Ollama

Install them the way a new user would, before you start the clock:

- Cursor from cursor.com, or Codex CLI (`npm install -g @openai/codex`), signed in with a test
  account;
- Ollama from ollama.com (optional for search and the briefing; the script reports SKIP without it).

## 3. Follow the README

Note the time, then follow README "Other clients: Cursor, Codex, Claude Desktop" from the top: uv,
`uv tool install memlane`, `memlane init --with basic-memory`, `memlane mcp-config cursor` (or
`codex`), and paste the entry into the client's config by hand.

Write down every step where the README was unclear or wrong.

## 4. The script

Copy `tools/clean_account_check.py` from this repository into the account (it needs only Python
3.10+ and does not import memlane), then:

```bash
python3 clean_account_check.py --seed --started 14:05   # the time you noted in step 3
```

It writes two made-up notes, a cloud one and a local canary, each with a random token, saved in
`clean-check-tokens.json` in memlane's state folder (`memlane paths` shows it). Then it checks: the version, the
briefing (cloud token in, local token out, at most 6,000 characters), the printed Cursor and Codex
entries, a search through the server Cursor's entry starts (with a desktop app's bare PATH), that
nothing was created in `~/`, Ollama, and the time. Each
line says PASS, FAIL or SKIP; it exits 0, 1 on a failure, 2 when it refused.

## 5. In the client

- Cursor: open any folder, turn `basic-memory` on in the MCP settings, and ask the agent to search
  your memory for the `cloud` token in `clean-check-tokens.json`. It must find the note. Ask for the
  `local` token: it must find nothing.
- Codex: the same, in `codex` (`/mcp` lists the server).
- The briefing: `memlane brief --cwd .`, pasted as the first message, or `codex "$(memlane brief --cwd .)"`.

## 6. Clean up

```bash
python3 clean_account_check.py --cleanup
```

Then log out and remove the account: `sudo userdel --remove memlane-check`.

## What to record

The date, the distribution, the client and its version, the script's output, the minutes it took,
and the README steps that were unclear. Passing closes the clean-account rows in
`docs/open-points.md`.
