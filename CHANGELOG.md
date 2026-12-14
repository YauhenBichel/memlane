# Changelog

## 1.2.1 (unreleased)

Demo, benchmarks, and a corrected one-line description. Stacks on 1.2.0.

- `memlane bench [--facts 167] [--repeat 3] [--format text|json]`: times `--version` (startup), a
  cold and a warm `recall --refresh`, one project's refresh, and a first and a warm `brief`, each as
  a subprocess on a fresh synthetic store of long one-line facts (about 1,500 characters on
  average, some near 3 KB) in a temporary folder. HOME, the XDG folders and MEMLANE_HOME point into
  that folder and `MEMLANE_*`, `HARNESS_*`, `LLM_HOPS_*`, `CLAUDE_*` and `BASIC_MEMORY_*` are not
  passed on, so your own store, config and state are never read; a test checks a stand-in home is
  left unchanged. JSON schema `memlane-bench/1`. Method, results and limits: docs/benchmarks.md.
- docs/demo/demo.tape: a VHS recording of `init`, `brief`, a fact with an obviously fake key held
  back by the scanner, `doctor` and `stats`, in a throwaway home with made-up facts
  (docs/demo/demo_facts.py, which refuses to write outside the temporary folder). Render with
  `vhs docs/demo/demo.tape`; the README shows docs/demo/demo.gif.
- README and package description: "nothing leaves your machine" was wrong for cloud facts, which
  are briefed to the cloud model by design. Now: private notes never leave your machine.
- Publishing: the PyPI upload now uses a project-scoped API token from the `pypi` environment secret
  `PYPI_API_TOKEN`, because Trusted Publishing was refused (invalid-publisher) for this release.

## 1.2.0 (2026-12-13)

Recall tiers ranked and trimmed, so more facts reach llm-harness's per-tier limit
(`HARNESS_MEMORY_TIER_CHARS`, 2,000 characters). Stacks on 1.1.0.

- The cloud tiers (`cloud_reviewed`, `cloud`) hold one compact line per fact:
  `<title>: <summary> (note: <file name>)`, at most `[recall] line_chars` characters (new, default
  200, 80 to 2,000, counted in UTF-16 units as llm-harness counts). The summary is the note's
  `description:` frontmatter, else the first sentence of its body; long lines end at a word with
  "…". The full fact stays in the store and the briefing. On a synthetic store of 167 facts of about
  1,500 characters, the facts that fit per cloud tier went from 1 to 10.
- Every tier is ranked by one deterministic key: pinned, then the project's facts before the global
  ones, then later updated day (UTC), then the shorter line, then the path. Project snapshots used to
  list the global facts first, ordered by type; the briefing keeps that order.
- The local tier keeps whole facts: its MEM-LOCAL fingerprints are computed over them.
- The scan reads the whole fact and its line together (one scan and one cache entry per fact), so a
  secret anywhere in the body or `description:` still holds the fact back.
- No format change: `schema` stays 1 and llm-harness reads the snapshots unchanged.
- The tier counts in the metrics log describe the lines as written; `memlane stats` shows `fit`
  per tier.
- Cost: refresh times unchanged within noise (`tools/bench_recall.py`: cold 3.14 to 3.17 s, warm 0.18
  to 0.19 s); building the lines costs about 20 µs per 3 KB note.

## 1.1.0 (unreleased)

Monitoring (backlog row 161): a local metrics log and `memlane stats`.

- Each recorded command (`brief` and its hook, `recall --refresh`, `observe --mark` and `--pending`,
  `review propose|show|apply`, `migrate --plan|--apply|--verify`, `doctor`) appends one line to
  `<state>/metrics.jsonl`: time, command, duration, exit status, a one-word status and counts only.
  No fact text, title, note path, folder path or secret; keys and values are checked before writing.
  The README lists every field.
- Counts include recall refresh times per scope, scan-cache hits and misses, each tier's facts and
  characters and how many are past llm-harness's per-tier limit (`HARNESS_MEMORY_TIER_CHARS`, 2000;
  counted as llm-harness cuts, in UTF-16 units), facts the scan holds back, observer results and
  queue, inbox and review-queue sizes, and notes per scope.
- The file is 0600 in a 0700 folder, refuses symlinks, rotates at `[metrics] max_bytes` (2 MB) to one
  older file, and a failed write never fails the command. `[metrics] enabled = false` or
  `MEMLANE_METRICS=0` turns it off. A config error writes nothing.
- `memlane stats [--since 7d] [--format text|json] [--no-hops]`: p50/p95 per command with the trend
  against the window before, refresh and tier details, and a "what to fix" list from fixed rules
  (README, "Monitoring"). JSON schema `memlane-stats/1`. Optionally asks llm-hops on this machine
  (loopback only, 0.4 s timeout) how many llm-harness requests carried memory; "unavailable"
  otherwise. llm-hops does not list the `memory` attribute in its trace summaries yet, so today this
  always reads "unavailable".
- `doctor` has a metrics section: it warns when the file is missing or cannot be written.
- `tools/bench_metrics.py` measures the cost: under 3 ms per command on a 500-note, 30-scope store
  (budget 5 ms). The tier counts got an ASCII fast path for that.

## 1.0.1 (unreleased)

Faster recall refresh (backlog row 160). Measured with `tools/bench_recall.py` on a synthetic store
of 500 notes, 30 scopes and 170 global facts of about 3 KB each: a full `memlane recall --refresh`
went from 29.1 s to 3.1 s cold and 0.18 s warm, and the brief-path refresh with a scan from 7.9 s
to 0.045 s.

- The cause: detect-secrets' Base64 and Hex high-entropy plugins ran on every fact (one line of
  about 3 KB), and their findings were then discarded. They are now switched off before the scan;
  the other plugins and memlane's own rules find the same as before.
- A scan cache, `<state>/recall-scan-cache.v1` (0600, hashes only, no text), remembers facts found
  clean. Its keys are bound to the scanner's identity (memlane version, rules, detect-secrets
  version), so an upgrade or a rule change rescans everything. Flagged facts are never cached.
  See docs/recall-snapshot.md.
- Fix: the refresh after `memlane brief` (and its SessionStart hook) ran with no scanner, so a
  flagged cloud fact the briefing had not scanned this time went back into the `global` and project
  snapshots. That refresh now scans, through the cache.
- Global facts are read once per refresh instead of once per scope.
- `tools/bench_recall.py`: the benchmark, with `--profile`.
- After upgrading, run `memlane recall --refresh` once to warm the cache; otherwise the first
  session start scans `global` and the current project once.

## 1.0.0 (unreleased)

Other clients and the 1.0 release (design 12, P7). VS Code, Zed and Windsurf are left for later.

- `memlane mcp-config cursor|codex|claude-desktop [--command PATH]` prints the MCP entry for that
  client: JSON `mcpServers` for Cursor and Claude Desktop, a `[mcp_servers.basic-memory]` TOML table
  for Codex (with `startup_timeout_sec = 30`). It names memlane by its full path, carries only the
  folder variables that are set plus `BASIC_MEMORY_MCP_PROJECT=memory`, and always serves `memory`,
  never `memory-local`. It only prints: where to paste it goes to stderr, and no config is edited.
- `memlane brief --format text|json`: the JSON form (`memlane-brief/1`) holds the scope, status,
  size, the fenced context and each briefed fact, for scripts and other clients' hooks. `--format`
  and `--hook` cannot be combined.
- README: a 15-minute start for Cursor or Codex users without Claude Code, with Ollama optional.
- SECURITY.md: the other clients, and the guardrail-not-a-boundary rule for them; 1.x supported.
- `tools/clean_account_check.py` and `docs/clean-account-test.md`: the hand-run acceptance test in a
  new Linux account. The script refuses a store it did not seed.
- PyPI classifier `Development Status :: 4 - Beta` until the clean-account test has passed.

## 0.6.0 (unreleased)

Recall snapshots for llm-harness (design 8.1, P6). The design numbers this step 0.5.0; since the
migration apply shipped as 0.5.0, it ships as 0.6.0.

- memlane writes `<state>/recall/<scope>.json` (default `~/.local/state/memlane/recall/`, the folder
  llm-harness reads): one for `global` and one per project folder in the store. Each holds three
  whole tiers in briefing order (`cloud_reviewed`, `cloud`, `local`) and the `sha256-64` fingerprints
  of every 8-word window of every local fact, which llm-harness's MEM-LOCAL guard checks. The format
  is `docs/recall-snapshot.md` and `contracts/recall-snapshot.v1.schema.json`; the fingerprint
  vectors in `contracts/fingerprint-vectors.json` are shared with llm-harness and tested.
- Files are 0600 in a 0700 folder, written through a temp file and a rename; an unchanged snapshot is
  not rewritten, a snapshot over 4 MiB is not written (the previous one stays), and snapshots of
  scopes that are gone are removed only when memlane wrote them.
- Refreshed by `memlane recall --refresh [--scope S]`, by `brief` (global and the current project),
  and after `migrate --apply` and `review apply`. A cloud fact the scan flags is held back from the
  cloud tiers. A failing refresh never fails the hook or the store change.
- `memlane recall` prints each snapshot's state and counts, never a fact's text. `doctor` gains a
  recall section: the vectors self-test, each file judged as llm-harness judges it (mode, owner,
  size, JSON, schema, scope, fingerprints), missing and stale snapshots, and how many local facts are
  under 8 words and so not guarded.
- `[recall] snapshots = true` and an optional `dir` in `config.toml`.
- `review`'s `short-local` check counts words the way the fingerprint does.

## 0.5.0 (unreleased)

Migration apply. 0.3.0 kept the number 0.2.0 for this step; since 0.3.0 and 0.4.0 came first, it
ships as 0.5.0 and 0.2.0 stays unused.

- `memlane migrate --apply PLAN.json` writes one note per planned fact into the store: cloud facts
  to `memory/`, local facts to `memory-local/`, under `global/`, `projects/<slug>/` or
  `inbox/unscoped/` by the plan's scope, with `title`, `type`, `permalink`, `scope`, `sensitivity`,
  `source`, `source_sha256`, `created` and `reviewed`, and `merged_from` for merged duplicates. Then
  one git commit per changed store project and one Basic Memory re-index.
- The source is only read. Every file is hashed again before use; a file that changed since the plan,
  is gone or is not UTF-8 is skipped (a merge group as a whole), and so is a note whose scan finds
  something. Refused facts are never written.
- Nothing is overwritten: an identical note counts as done, a different file at the target blocks
  the whole run. Running the same plan twice writes nothing the second time. `--dry-run` writes
  nothing.
- A merge group holding a local fact is written as local. Output names local facts by their entry
  number only.
- `memlane migrate --verify PLAN.json` checks every note against the plan and its content, that the
  originals are present and unchanged, and that no refused fact reached the store.
- The plan gains a `sensitivity` field per fact (`cloud` when a plan has none) and a column in
  `plan.md`.

## 0.4.0 (unreleased)

Stale-fact review.

- `memlane review propose` finds candidates in the store: facts not reviewed for a while that name a
  version, date, port, path or count; facts whose `source` file changed since `source_sha256`;
  `unscoped` inbox facts; very short local facts; and pairs of similar facts in the same project and
  scope. It asks the observer's model for proposals (`keep`, `edit`, `merge`, `delete`, `rescope`)
  in a fixed schema (`prompts/review.v1.schema.json`) and writes `<state>/review/<date>.json` and
  `.md`. Facts from the observer's queue (`<state>/review/queue.jsonl`) become `add` proposals.
- `propose --no-model` lists the candidates and their reasons, never their text, and sends nothing.
- `memlane review show` prints a review; local facts' text is hidden unless `--include-local`.
- `memlane review apply --accept 1,4 --reject 2` applies the accepted proposals and makes one git
  commit per changed store project. Each note's SHA-256 at proposal time is checked first: a note
  edited since is skipped, never overwritten. Deleted and merged-away notes are quarantined, not
  removed. Changed notes get `reviewed: <today>`. Rejected proposals are not proposed again for 90
  days. `--dry-run` changes nothing.
- Local facts are sent to a model only with the `llm-harness` profile, after `/route/explain` says
  the route is local and locked. A fact with a scan hit is never sent; proposed text is scanned
  before it is written.
- `rescope` only moves a fact to global or to the project it came from.
- `doctor` shows the newest review and how many proposals are still open.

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
