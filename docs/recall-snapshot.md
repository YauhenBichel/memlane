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
- Each fact is `{id, text}`. `id` is the note's path in the store; ids never reach a prompt. `text`
  is non-blank and on one line:
  - in `cloud_reviewed` and `cloud` (since memlane 1.2.0), the fact's compact line (below);
  - in `local`, the whole fact: `<title>: <body>` with the body's whitespace folded to single spaces,
    as in the briefing. The fingerprints are computed over this text.

## Compact lines (cloud tiers)

Since 1.2.0 each cloud fact is one line of at most `[recall] line_chars` characters (200 by default,
80 to 2,000; counted as llm-harness counts, in UTF-16 units):

```text
<title>: <summary> (note: <file name>)
```

- `<summary>` is the note's `description:` frontmatter when it has one (Claude Code's memory files
  and migrated notes do), else the first sentence of the first body line that is not the title
  (leading `#`, `>`, `-`, `*` or `1.` markup removed). Whitespace is folded to single spaces.
- When the summary only repeats the title, the line is the title; when it starts with the title, the
  title is not repeated.
- A line that would pass the limit is cut at a word (if one is within the last third) and ends with
  `…`. A file name over 60 characters is cut too.
- `(note: <file name>)` is the note's file name without `.md`; it finds the full fact in the store
  (`memlane`, Basic Memory, or `grep`). The full fact is never changed and stays in the store and in
  the briefing.

200 characters is one title and one sentence of a typical fact, and with llm-harness's default
2,000-character tier budget it guarantees at least ten facts per tier (a 3 KB fact used to fill the
budget alone). Lower it to fit more, shorter lines.

The secret scan sees the whole fact and its compact line together, so a secret anywhere in the body
or in `description:` holds the fact back from both cloud tiers, as before.

This changes only what `text` holds, not the format: `schema` stays 1 and llm-harness reads the files
as before.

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

`global.json` holds the global facts. A project snapshot holds the project's facts and the global
ones. Since 1.2.0 every tier is ordered by the same five rules, each deciding only the ties of the
one before:

1. pinned (`pin: true`) first;
2. in a project snapshot, the project's facts before the global ones;
3. updated on a later day first (the file's modification time, in whole UTC days, so a batch written
   together, such as a migration, ties and falls to the next rule);
4. the shorter `text` (in that tier) first, so more facts fit;
5. the `id`, so the order never depends on the file system.

The same input always gives the same file. Before 1.2.0 the global facts came first, ordered by type
(rule, preference, fact, reference) after the pin; the briefing still uses that order.

memlane writes every tier whole. llm-harness cuts each tier to `HARNESS_MEMORY_TIER_CHARS` (2,000
characters of `text` by default) by whole facts from the front, and stops at the first fact that does
not fit. A fact is one compact line in the cloud tiers, so the cut always lands between lines, and at
least `HARNESS_MEMORY_TIER_CHARS // line_chars` facts reach the model. The order is the rank.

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
