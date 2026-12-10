# Contributing

```bash
uv sync
git config core.hooksPath .githooks     # the privacy guard runs on every commit
uv run ruff check . && uv run mypy && uv run pytest
```

## Made-up data only

memlane handles people's private facts, and this repository is public. Every fixture, example and
doc uses made-up data: `alice`, `/Users/you/`, `example.com`. `tools/privacy_guard.py` refuses a commit
(and CI refuses a pull request) holding a real-looking home path, a secret, an e-mail address, or any
line from your own facts (see its docstring for the private lists it reads from outside the repo).
Mark a deliberately synthetic test line with `privacy-guard: allow`. Never paste a migration plan,
a store note or anything from `~/.claude/projects/*/memory/` into an issue, a test or a commit.
