# Open points for 0.1.0 to 1.0.0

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
| Publishing to PyPI | Uses the project-scoped token `PYPI_API_TOKEN` in the `pypi` environment; rotate it on PyPI and with `gh secret set PYPI_API_TOKEN --env pypi` | Owner |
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
| llm-harness recall with real snapshots: llm-hops p95 stays within 5 ms, and MEM-LOCAL holds a request that quotes a local fact | Tested with synthetic snapshots and llm-harness's fixtures only | Owner, live check |
| The first `memlane recall --refresh` on the real store | Not run; tests use synthetic stores only | Owner |
| Local facts in `inbox/` and `history/` are in no snapshot, so MEM-LOCAL has no fingerprint of them | Conservative choice in 0.6.0: the fingerprints are exactly the local tier's shingles, which keeps llm-harness's fast path; the design does not say | Owner, decide |
| A cloud fact the scan flags is held back from the snapshot, not quarantined by the refresh | Conservative choice in 0.6.0 (`brief` and `memlane scan --all` still quarantine); the design does not say | Owner, decide |
| Snapshots are on by default (`[recall] snapshots = true`) | Chosen because they feed MEM-LOCAL; set it to false to write none | Owner, decide |
| A snapshot over 4 MiB keeps the previous file and reports an error | Conservative choice in 0.6.0; llm-harness would ignore the whole file and its fingerprints | Owner, decide |
| Publishing 0.6.0 to PyPI | Same publisher, tag `memlane--v0.6.0` | Owner |
| `mcp-config` has no option to serve `memory-local` to a client that runs only local models | Conservative choice in 1.0.0: it always serves `memory`; design 10.2 says these clients may reach cloud models | Owner, decide |
| Codex's `startup_timeout_sec` key in the printed `[mcp_servers.basic-memory]` table | Set to 30 from Codex's documented MCP options, not checked against a running Codex; if Codex ignores it, its default (10 s) may be too short for Basic Memory | Owner, clean-account test |
| Claude Desktop's config path on Linux | `mcp-config claude-desktop` names the macOS path only | Owner |
| Search through MCP in a real Cursor and a real Codex session | Tested with a fake MCP server; `tools/clean_account_check.py` drives the real server the printed entry starts, not the client | Owner, clean-account test |
| The Linux clean-account test: a new user, Cursor or Codex plus Ollama, no Claude Code, no yserver, search and a briefing in under 15 minutes | Steps in `docs/clean-account-test.md`; not run yet | Owner |
| PyPI classifier for 1.0.0 | Conservative choice: `Development Status :: 4 - Beta` until the clean-account test passes; `5 - Production/Stable` after | Owner, decide |
| Publishing 1.0.0 to PyPI | Same publisher, tag `memlane--v1.0.0`, after the clean-account test | Owner |
