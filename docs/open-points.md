# Open points for 0.1.0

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
