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

## Top bar (Argos) — INSTALLED 2026-12-23 (GNOME Shell 51.1)

`status` is the feed: **cache-only** (never opens an agent DB, never scans —
enforced by a unit test), totals via SQLite SUM/GROUP BY, ~60 ms wall, ~20 MB.

Installed pieces (sources of truth kept in `install/`, deployed copies here):

- **Extension**: p-e-w/argos master (declares GNOME 51 support) cloned to
  `~/argos-src`, symlinked as
  `~/.local/share/gnome-shell/extensions/argos@pew.worldwidemann.com`, and
  added to `org.gnome.shell enabled-extensions` (the running shell cannot see
  a newly symlinked extension on Wayland, so `gnome-extensions enable` failed;
  the gsettings key is read at login — same end state).
- **Plugin**: `~/.config/argos/tokenlens.1m+.sh` — runs `status --argos`
  every 60 s and when the menu opens (verified against Argos's
  `utilities.js parseFilename`). Cache only — never scans on refresh.
- **Scan timer**: `~/.config/systemd/user/tokenlens-scan.{service,timer}` —
  every 3 min, `MemoryMax=128M`, `Nice=10`, absolute paths, user-level only.

Button: compact today total only (`118.7M`); amber when stale. Dropdown:
summary (Today / Yesterday / 7 days / 30 days), per-day bars for the last 7
and 30 days (`--Thu 24  ████░░░░░░  118.7M` — monospace, fixed width, scaled
to the max day, newest first), agent splits (today with per-model `----`
level-2 submenus, 7d, 30d — zero agents hidden; agents with <30 days of data
in the window are labelled honestly, e.g. `(10 days of data)`), last-scan
time, `Refresh` (cache-only re-read) and `Scan now` (click action).
`unescape=false` stops Argos compressing whitespace so columns align; the
`--`/`----` nesting is verified against Argos `utilities.js parseLine`.
Exact counts live in `--json` and the plain terminal view; the dropdown
uses human-short numbers only.

History: the cache holds each source's full history from the first scan
(no backfill needed). Sources with less than 30 days of data are labelled
as such rather than padded.

Note: the Hermes DB is live while you chat, so the button will show amber
between timer scans — honest (numbers are as of the last scan, ≤3 min old).

### Uninstall

    systemctl --user disable --now tokenlens-scan.timer
    rm ~/.config/systemd/user/tokenlens-scan.service ~/.config/systemd/user/tokenlens-scan.timer
    systemctl --user daemon-reload
    rm ~/.config/argos/tokenlens.1m+.sh
    rm ~/.local/share/gnome-shell/extensions/argos@pew.worldwidemann.com   # the symlink only
    rm -rf ~/argos-src
    # remove from enabled list (after next login, or edit gsettings directly):
    gnome-extensions disable argos@pew.worldwidemann.com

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

43 tests with synthetic fixture DBs (real data never touched by tests),
including a cache-only enforcement test for `status`, the
skip-unchanged-files rule for `scan`, 7d/30d window sums vs direct SQL,
bar-scaling edge cases (zero day, max day, all-zero window) and
zero-agent hiding.

## Layout

    tokenlens     CLI entry (stdlib only)
    tl/           db · discover · cache · collectors · cli
    tests/        unit tests (unittest)
    tools/        read-only schema/accounting probes (evidence for FINDINGS.md)
    .cache/       our cache DB — the only file TokenLens writes
