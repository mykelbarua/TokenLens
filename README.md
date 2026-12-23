# TokenLens v1

Lean token accounting you can trust, from local agent databases.
**Hermes · OpenCode · ZCode** — Python stdlib only, read-only against agent DBs,
no network, no installs, no dollar costs, no GUI.

## Run

    ~/tokenlens/tokenlens doctor            # paths found, schema OK/missing, row counts
    ~/tokenlens/tokenlens scan              # incremental scan (cache by file mtime/size)
    ~/tokenlens/tokenlens today             # per-agent + per-model totals for today
    ~/tokenlens/tokenlens sessions --limit 20
    ~/tokenlens/tokenlens status            # cache-only bar feed (top bar)
    ~/tokenlens/tokenlens status --json     #   machine-readable (+ elapsed_ms)
    ~/tokenlens/tokenlens status --argos    #   Argos/BitBar panel format

`today`/`sessions`/`status` read the cache and warn when a source changed
since the last scan. `scan` is safe to rerun anytime; unchanged files are
skipped by mtime/size fingerprint; `--force` rescans everything.

## Top bar (Argos) — prepared, NOT installed

`status` is the feed for the top-bar extension. It is **cache-only**: it never
opens an agent database and never scans (enforced by a unit test that fails if
`status` touches `ro_open` or any scanner). All totals are computed inside
SQLite with SUM/GROUP BY — rows are never fetched and looped in Python.
Full process: ~60 ms wall, ~20 MB peak RSS.

- `--argos` prints the [p-e-w/argos](https://github.com/p-e-w/argos) (GNOME
  Shell) / BitBar plugin format: button line = today's total (compact, e.g.
  `299.3M tokens today`), dropdown = per-agent totals with per-model `--`
  submenus, last-scan time, and — when a source changed since the last scan —
  a red `STALE` item plus a click-to-run `tokenlens scan` action.
- `--json` returns the same data plus per-counter breakdowns (input/output/
  cache_read/cache_write/reasoning per model), per-source states, and
  `elapsed_ms`.

Note: the Hermes DB is live while you chat, so `status` will often report
STALE right after activity — that is honest (numbers are as of the last
scan). Keeping the bar fresh requires a periodic scan (timer/cron) — deferred
until explicitly requested.

## What counts as what (full proof: FINDINGS.md)

| agent    | source                        | input                                                        | total |
|----------|-------------------------------|--------------------------------------------------------------|-------|
| hermes   | `session_model_usage` ledger  | already NET of cache (source code + 526-row proof)           | in + out + cache_r + cache_w |
| zcode    | `model_usage` per request     | GROSS of cache_read → **subtracted** (10733/10733 identity)  | net_in + cache_r + cache_w + out |
| opencode | `session_v2` (+ legacy db)    | NET of cache (129-row proof); reasoning independent (7-row)  | in + out + reasoning + cache_r + cache_w |

`reasoning` is a subset of output for hermes/zcode (shown, never added); a
separate additive counter for opencode. Day = local date: hermes batches land
on their completion date, zcode is exact per request, opencode uses delta
tracking (first sight → creation date, growth → update date).

## Safety

- Agent DBs opened `mode=ro` with busy_timeout 2000 ms (WAL-safe vs the live gateway).
- Only `~/tokenlens/.cache/tokenlens.db` is written (gitignored).
- Message bodies, auth tables and keys are never read; token columns, ids and
  timestamps only. Rows streamed (`fetchmany`), aggregates only — no DB in RAM.

## Tests

    cd ~/tokenlens && python3 -m unittest discover -s tests -t . -v

38 tests with synthetic fixture DBs (real data never touched by tests),
including a cache-only enforcement test for `status` and the
skip-unchanged-files rule for `scan`.

## Layout

    tokenlens     CLI entry (stdlib only)
    tl/           db · discover · cache · collectors · cli
    tests/        unit tests (unittest)
    tools/        read-only schema/accounting probes (evidence for FINDINGS.md)
    .cache/       our cache DB — the only file TokenLens writes
