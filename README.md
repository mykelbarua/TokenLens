# TokenLens v1

Lean token accounting you can trust, from local agent databases.
**Hermes · OpenCode · ZCode** — Python stdlib only, read-only against agent DBs,
no network, no installs, no dollar costs, no GUI.

## Run

    ~/tokenlens/tokenlens doctor            # paths found, schema OK/missing, row counts
    ~/tokenlens/tokenlens scan              # incremental scan (cache by file mtime/size)
    ~/tokenlens/tokenlens today             # per-agent + per-model totals for today
    ~/tokenlens/tokenlens sessions --limit 20

`today`/`sessions` read the cache and warn when a source changed since the last
scan. `scan` is safe to rerun anytime; `--force` rescans everything.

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

28 tests with synthetic fixture DBs (real data never touched).

## Layout

    tokenlens     CLI entry (stdlib only)
    tl/           db · discover · cache · collectors · cli
    tests/        unit tests (unittest)
    tools/        read-only schema/accounting probes (evidence for FINDINGS.md)
    .cache/       our cache DB — the only file TokenLens writes
