# Benchmarks

`memlane bench` times the paths that run on every session start and after every store change, on a
throwaway synthetic store. It never reads or writes your own store, config or state.

```bash
memlane bench                      # 167 facts, 3 runs per step, a table
memlane bench --repeat 5 --format json
memlane bench --facts 500          # a bigger store
```

## Method

- Each run makes a fresh folder with `tempfile.TemporaryDirectory` and writes a made-up store into
  it: 167 facts (by default) in `global` and four projects, about 5% of them in `memory-local/`.
  Each fact is one long line like a real one: about 1,500 characters on average, about 8% close to
  3 KB, with the code spans, paths, URLs and commit hashes real notes quote. The text is random words
  from a fixed list (seeded, so every run writes the same store).
- Every step runs `python -m memlane ...` as a subprocess, so each time is the whole command as a
  hook sees it: interpreter start, imports, config, the work, and the metrics line. The subprocess's
  `HOME`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME` and `MEMLANE_HOME` all point into the
  temporary folder, and variables that could point elsewhere (`MEMLANE_*`, `HARNESS_*`, `LLM_HOPS_*`,
  `CLAUDE_*`, `BASIC_MEMORY_*`, other `XDG_*`) are not passed on. `tests/test_bench.py` checks that a
  run leaves a stand-in home with its own config, state and store byte-for-byte unchanged.
- The steps, in order, on the same store:

  | step | command | what it shows |
  |---|---|---|
  | startup | `memlane --version` | the floor every command pays |
  | refresh, cold | `recall --refresh` | first full refresh: no scan cache, every fact scanned |
  | refresh, warm | `recall --refresh` | nothing new: cache hits only |
  | refresh, one project | `recall --refresh --scope demo-0` | one scope's snapshot |
  | brief, first | `brief --cwd <demo-0 repo>` | first session start: scans global and the project, then refreshes them |
  | brief, warm | the same again | a normal session start on an unchanged store |

- `--repeat N` (default 3) runs the whole sequence N times, each on a fresh store, and reports the
  median and the minimum.

## Results (synthetic store, this Mac)

memlane 1.2.1, Python 3.12.12, macOS 27.2 on an Apple M3 Pro, `memlane bench --repeat 5`: 167 facts,
5 scopes, 1,539 characters on average, longest line 2,994. Wall-clock seconds.

| step | median | min |
|---|---:|---:|
| startup | 0.109 | 0.100 |
| refresh, cold | 0.715 | 0.707 |
| refresh, warm | 0.174 | 0.168 |
| refresh, one project | 0.173 | 0.159 |
| brief, first | 0.580 | 0.563 |
| brief, warm | 0.172 | 0.165 |

So a session start on a warm store costs about 0.17 s, of which about 0.1 s is starting Python.
The cold cost is the secret scan of every fact once; the scan cache keeps it off later runs.

## Real store

| store | facts | scopes | refresh, cold | refresh, warm | brief, warm |
|---|---:|---:|---:|---:|---:|
| owner's store | owner to fill | | | | |

`memlane bench` does not measure your own store, on purpose. To fill this row, time the released
commands on your own store and write down counts and seconds only, never fact text or paths.
`memlane stats` reports the same timings from the metrics log.

## Limits

- Synthetic text is not your text: the secret scan's cost depends on what a line holds (long URLs,
  base64, many quoted tokens cost more), so a real store can be slower or faster per fact.
- No Basic Memory, no observer and no git operations are timed; `brief` here is the CLI, not the
  `--hook` JSON path (they share the work).
- Times include interpreter start and depend on the machine, its load and the disk cache; compare
  runs on one machine, not across machines. Small stores are dominated by startup.
- The scan cache is keyed to memlane's version and rules, so the first refresh after an upgrade is
  a cold one.
- `tools/bench_recall.py` (in-process, with `--profile`) and `tools/bench_metrics.py` (the cost of
  the metrics log) remain for development; `memlane bench` is the one that ships.
