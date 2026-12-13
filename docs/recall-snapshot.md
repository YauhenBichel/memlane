# Recall snapshot, version 1

memlane owns this contract; llm-harness reads it (its `src/recall.ts`) and keeps a copy of the schema
and the fingerprint vectors in `test/fixtures/recall/`. The schema is
[`src/memlane/contracts/recall-snapshot.v1.schema.json`](../src/memlane/contracts/recall-snapshot.v1.schema.json);
the vectors are [`src/memlane/contracts/fingerprint-vectors.json`](../src/memlane/contracts/fingerprint-vectors.json).
Both sides run the vectors in their tests. A change to either file is a change to the contract and
goes to both repositories.

## Where

One file per scope: `<dir>/<scope>.json`.

- `<dir>` is `[recall] dir` in memlane's `config.toml`, else `<state>/recall`, where `<state>` is
  `$XDG_STATE_HOME/memlane` or `~/.local/state/memlane`. llm-harness reads `HARNESS_MEMORY_DIR`, else
  the same default. Set both when you move it.
- `<scope>` is `global` or a project slug, and matches `^[a-z0-9][a-z0-9._-]{0,63}$` without `..`.
  The `scope` field equals the file name without `.json`. llm-harness picks the file from the
  request's `x-llm-memory-scope` header, else `global`.

memlane writes `global.json` and one file for every valid slug that has a folder under `projects/`
in `memory/` or `memory-local/`.

## Format

```json
{
  "schema": 1,
  "scope": "shop",
  "generated_at": "2026-12-10T12:00:00Z",
  "generator": "memlane 0.6.0",
  "tiers": {
    "cloud_reviewed": [{"id": "memory/global/style.md", "text": "Style: Answer in short sentences."}],
    "cloud": [{"id": "memory/global/style.md", "text": "Style: Answer in short sentences."}],
    "local": [{"id": "memory-local/projects/shop/staging.md", "text": "Staging: ..."}]
  },
  "fingerprints": {"algorithm": "sha256-64", "words": 8, "hashes": ["0123456789abcdef"]}
}
```

- `schema` is the integer 1. A reader that sees a higher number gives no recall but still uses the
  fingerprints.
- `generated_at` (UTC, `%Y-%m-%dT%H:%M:%SZ`) and `generator` are for people; llm-harness ignores them.
  memlane removes a snapshot of a scope that is gone only when `generator` starts with `memlane`.
- Each fact is `{id, text}`. `id` is the note's path in the store; `text` is non-blank,
  `<title>: <body>` with the body's whitespace folded to single spaces, as in the briefing. Ids never
  reach a prompt.

## Tiers

- `local`: every note in `memory-local/`, and every note in `memory/` whose `sensitivity` is not
  exactly `cloud`. llm-harness adds them only to a request locked to the local model.
- `cloud`: every other note.
- `cloud_reviewed`: the `cloud` facts with a non-empty `reviewed:` field, the same ids. llm-harness
  may add these before its routing decision.

Facts come from `global/` and `projects/<slug>/` only, never from `inbox/` or `history/`. Session notes
and empty notes are left out. A cloud fact whose `scope:` disagrees with its folder is left out (the
briefing leaves it out too); a local one stays in its folder's snapshot so that it is guarded. A
cloud fact the scan flags is left out of the cloud tiers and counted.

## Order and budget

`global.json` holds the global facts. A project snapshot holds the global facts first, then the
project's, in every tier. Global facts are ordered pinned first, then by type (rule, preference,
fact, reference, others), then newest first; project facts pinned first, then newest first.

memlane writes every tier whole. llm-harness cuts each tier to `HARNESS_MEMORY_TIER_CHARS` (2,000
characters of `text` by default) by whole facts from the front, and stops at the first fact that does
not fit. The order is the rank.

## Fingerprints

For each local fact's `text`:

1. Unicode NFKC, then lower case.
2. Words are runs of Unicode letters and digits (Python `[^\W_]+`, JavaScript `[\p{L}\p{N}]+` with the
   same result on the vectors).
3. Every window of 8 consecutive words, joined by one space, is hashed with SHA-256 over its UTF-8
   bytes; the hash is the first 8 bytes as 16 lowercase hex characters.
4. A fact under 8 words has no fingerprint, and MEM-LOCAL cannot catch it.

`hashes` is the sorted set of these hashes over the whole `local` tier, nothing more and nothing less.
llm-harness uses a fast word filter only when they match exactly; extra hashes still guard, more
slowly. It guards with the union of the fingerprints of every snapshot in the folder.

## Files

- The folder is 0700 and each file 0600, owned by the user. llm-harness refuses a file that group or
  others can write, that another user owns, or that is not a regular file.
- memlane writes a temp file in the same folder and renames it over the old one, so a reader never
  sees half a file. A snapshot whose content (apart from `generated_at`) is unchanged and whose mode
  is already 0600 is not rewritten.
- A file over 4 MiB (`HARNESS_MEMORY_MAX_BYTES`), or one that is not JSON, gives no recall and none of
  its fingerprints. memlane does not write a snapshot that would be over 4 MiB: the previous one stays
  and the refresh reports an error.

## When memlane writes

- `memlane recall --refresh [--scope S]`: every scope, or one; scans the cloud facts first.
- `memlane brief` (and its SessionStart hook): `global` and the current project. It scans their
  cloud facts too, since the briefing scans only the notes changed since its last scan; facts
  already known clean are skipped through the scan cache (below). A failure never fails the hook.
- After `memlane migrate --apply` and `memlane review apply` (not with `--dry-run`): every scope. A
  failure prints a warning; the command still succeeds.
- `[recall] snapshots = false` writes none.

## The scan cache

`<state>/recall-scan-cache.v1` (mode 0600, in the 0700 state folder) lets a refresh skip facts it
has already scanned and found clean. It holds only SHA-256 hashes, each over the scanner's identity
and the fact's exact text, and never any text. The identity covers the memlane version, the
vendored rules, the extra rules from config, the detect-secrets version and the skip settings, so
an upgrade or a rule change makes every fact be scanned again. Flagged facts are never cached and
are scanned on every refresh. A cache file that is not a regular file of yours, is readable by
others, is too large, or is not the expected JSON is ignored and rewritten. A full refresh drops
hashes it no longer used; a one-scope or brief refresh keeps them. Deleting the file is safe: the
next refresh scans everything once.

`memlane recall` and `memlane doctor` check the files the way llm-harness does and print counts only.
