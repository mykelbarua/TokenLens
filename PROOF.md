# TokenLens — PROOF (v1)

Date: 2026-12-23 · Method: `tools/proof.py` — for one **finished older session
per agent** (idle ≥ 7 days, counts cannot move), TokenLens cache numbers vs
**direct SQL written independently of `tl/collectors.py`**, side by side.
All agent DBs opened read-only; token columns/ids/timestamps only.

## Result: ALL PASS — every counter matches exactly

### Total formulas (verified — full citations in FINDINGS.md)

- hermes: `total = input + output + cache_read + cache_write`; reasoning is a
  **subset of output, not added** — source `usage_pricing.py:743-750` reads
  reasoning from output-side detail fields only; 0/1177 rows violate.
- zcode: `total = (input − cache_read) + cache_read + cache_write + output`;
  reasoning **not added** (subset of output) — DB identities:
  provider_total == input+output on 10733/10733 cache rows; 0 reasoning>output
  rows (no readable CLI source on disk; proofs are the DB identities).
- opencode: `total = input + output + reasoning + cache_read + cache_write`;
  reasoning **added** (independent counter) — 7 rows reasoning > input+output
  make any subset relation impossible.

### Hermes · `local-e6dafb7b…dc4b` (deepseek-v4.1-flash, 56 calls, ended 2026-12-16 19:31)

| counter     | TokenLens | direct SQL (ledger) | match |
|-------------|-----------|---------------------|-------|
| input       | 241,570   | 241,570             | OK (NET of cache — no subtraction) |
| output      | 34,794    | 34,794              | OK |
| cache_read  | 4,154,624 | 4,154,624           | OK |
| cache_write | 0         | 0                   | OK |
| reasoning   | 19,460    | 19,460              | OK (subset of output) |
| total       | 4,430,988 | 4,430,988           | OK |

**Three-way agreement:** the independent `sessions` table row also equals both
(241570/34794/4154624/0/19460). Context: 224 settled sessions overall show
`sessions` < ledger (denormalized drift) — the ledger is the source of truth
(FINDINGS §1); this session agrees with both.

### ZCode · `sess_73aeec9b-baa5-416b-8a61-1e5c45a0580b` (gpt-6.1-sol, 52 requests, 2026-12-04 → 12-05)

| counter     | TokenLens | direct SQL                     | match |
|-------------|-----------|--------------------------------|-------|
| input (net) | 3,082,605 | 5,221,249 − 2,138,644 = 3,082,605 | OK |
| output      | 59,836    | 59,836                         | OK |
| cache_read  | 2,138,644 | 2,138,644                      | OK |
| cache_write | 0         | 0                              | OK |
| reasoning   | 44,914    | 44,914                         | OK (subset of output) |
| total       | 5,281,085 | gross_in + out = 5,281,085     | OK |

The subtraction is proven, not assumed: **10,733/10,733** rows with
cache_read > 0 satisfy `provider_total == input + output` (gross); 0 satisfy
the net equation (FINDINGS §2).

### OpenCode · `ses_dc741ca65ffe1s9I14TGma7gVC` (gpt-6.1-sol, 2026-12-03)

| counter     | TokenLens | direct SQL (session_v2) | match |
|-------------|-----------|-------------------------|-------|
| input       | 756,097   | 756,097                 | OK (NET of cache) |
| output      | 21,965    | 21,965                  | OK |
| cache_read  | 2,687,468 | 2,687,468               | OK |
| cache_write | 0         | 0                      | OK |
| reasoning   | 43,321    | 43,321                  | OK (independent counter) |
| total       | 3,508,851 | sum of all five         | OK |

Delta-tracked cumulative reconciles exactly to the single SQL row.

## Unit tests

`python3 -m unittest discover -s tests -t .` → **Ran 28 tests — OK**
(synthetic fixture DBs only; real data never touched by tests).

## Performance (this machine, 8 GB RAM, /usr/bin/time -v)

| run                              | wall   | peak RSS |
|----------------------------------|--------|----------|
| cold scan, all 4 sources (~16k rows) | 0.62 s | 23.8 MB |
| warm scan (all unchanged, skipped)   | 0.08 s | 19.2 MB |
| forced full rescan (all 4)           | 0.17 s | 24.3 MB |
| `today` (cache read)                 | 0.08 s | 19.8 MB |

Peak RSS ≈ 24 MB worst case. Hermes DB is live (gateway writes); scans take a
consistent WAL read snapshot and never block it (mode=ro, busy_timeout 2 s).

## Known approximations (documented, bounded)

- Hermes day-split: ledger batches average 1.8 h span (max 4.1 d, 234/1177 rows
  > 1 h) → a long batch lands on its completion date. Session totals unaffected.
- ZCode `cache_creation_input_tokens` is 0 across all 14,792 rows today; it is
  reported but not subtracted from input (inclusion unproven while always
  zero). Re-verify with the provider_total identity if it ever becomes non-zero.
- OpenCode first-sight attributes a session's full cumulative to its creation
  date; later growth to its update date (no per-day history exists in the DB).
