# Open points for 0.1.0 to 0.5.0

What the tests cannot show yet, and who checks it.

| Point | Status | Who |
| --- | --- | --- |
| Basic Memory's `default_search_type` setting takes effect in its MCP search tool | Unverified; set by `init`, not observed in a session | Owner, clean-account test |
| RAM per session: about 230 MB (text) and 430 MB (hybrid) | Figures from the P0 research, not re-measured | Owner |
| The plugin's `.mcp.json` and hook in a real install, and whether the launcher finds `memlane` on the PATH Claude Code passes | Tested with a fake PATH in `tests/test_launcher.py` only | Owner, clean-account test |
| Linux in practice | CI runs the tests on Ubuntu; no real session yet | Owner |
| The `project` table name the doctor's database canary reads (Basic Memory 1.1) | Read by P0 from Basic Memory 1.1, not checked against other versions; if it differs, doctor reports the database as unreadable | Next release |
| Nothing is created directly in `~/` (no `~/basic-memory`, no `~/.basic-memory`) in a real `init --with basic-memory` | Tested with a fake `bm`; doctor warns if either appears | Owner, clean-account test |
| Token cost of the briefing in a session | Measured in characters only | Owner |
| Publishing to PyPI | Needs a pending Trusted Publisher (environment `pypi`) and the tag `memlane--v0.1.0` | Owner |
| Observer, llm-harness profile: 3 real sessions give 3 history notes, and every call shows in llm-hops as client `memlane` with `locked: true` | Tested with a fake llm-harness only | Owner, live check with yserver up |
| Observer, Ollama on a machine without yserver | Tested with a fake OpenAI-compatible server only | Owner |
| The SessionEnd hook fires and the detached run survives the session start that launched it | Hook wiring tested; the background process is not run in tests | Owner, clean-account test |
| Quality of history notes from small local models (does a 1-8B model keep to the JSON schema?) | Bad answers are skipped and counted; the rate is unknown | Owner |
| The review queue (`<state>/review/queue.jsonl`) has no reader yet | Done in 0.4.0: `review propose` turns queued facts into `add` proposals | Done |
| Publishing 0.3.0 to PyPI | Same publisher, tag `memlane--v0.3.0` | Owner |
| Review on a real migrated store: useful candidates, sensible proposals, one commit per project | Tested with a synthetic store built by `migrate.make_plan` and a fake llm-harness only; waits for `migrate --apply` | Owner, after `migrate --apply` |
| Users with the `openai` profile (Ollama) cannot review local facts with a model | By design: local facts go only to a locked llm-harness route; `--no-model` still lists them | Owner, decide if a local-only profile check is wanted |
| Publishing 0.4.0 to PyPI | Same publisher, tag `memlane--v0.4.0` | Owner |
| `migrate --apply` on a real plan: notes land in the right scope, originals untouched, `--verify` passes, a second run writes nothing | Tested with synthetic source folders only | Owner, real apply |
| Claude Code's `autoMemoryDirectory` pointed at the store's `memory/inbox/claude/` (M8) | A setting in the owner's Claude Code config, not code | Owner |
| Publishing 0.5.0 to PyPI | Same publisher, tag `memlane--v0.5.0` | Owner |
