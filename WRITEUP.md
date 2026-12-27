# Mini Clinical Data Platform — Write-Up

## Design

Four Synthea CSVs become a pseudonymized DuckDB store (lowercase columns), clean CSVs, `rejected.csv`, `audit.json`, `research.json`, `data_quality.md`, and a FastAPI count service.

- **Cleaning & DuckDB (`pipeline.py`, `query_sql.py`):** In-memory string CSV load (no spilling), case-insensitive headers, required-column checks. Unicode whitespace trimmed; exact duplicates keep first row (1,249 removed). Nonblank patient IDs with 2+ distinct trimmed rows are quarantined. Dates require ASCII digits, keep calendar days (no timezone shift), reject impossible dates, and abort if shifts leave `0001–9999`. Invalid optional `STOP` dates become `NULL` (`invalid_stop_cleared`), keeping earliest `START`. Inversions (`STOP<START`, `DEATHDATE<BIRTHDATE`) are audited without dropping.
- **Drugs, categoricals & units:** Metformin maps from description (excluding negations like `non-metformin`) or blank-description RxNorm `860975` (mismatches audited). Salts stripped (`losartan`, `levothyroxine`); slashes become `" / "`. Exact `CATEGORIES` pairs keep `NULL` units (106,164). Numerics require finite decimal/scientific format. Known labs enforce canonical units (`unsupported_unit`; `"null"` treated as missing). Audited Synthea heuristics handle `10834-0` (`g/L`, `0<v<10` kept as `g/dL`, else `÷10`) and `2885-2` (`>20 g/dL` `÷10`).
- **Privacy & shifting:** Domain-separated HMAC-SHA256 (128-bit) pseudonymizes IDs, names, addresses, and shifts; blank salts and symlink outputs are rejected. `--shift-dates` adds a nonzero offset (≤365 days) after computing `age_at_start`. Unknown unit text is constrained against free-text identifiers.
- **Verification & serving:** `crosscheck.py` recomputes cohorts in pandas; HMAC sets must match in memory before publish. `api.py` opens DuckDB read-only per request, parameterizes SQL, matches exact drugs first (else `generic()`), returns 409 for mixed/noncanonical units, 403 for `<10`, and generic 422 errors. `report.py` emits aggregate-only `data_quality.md`, labeling overlapping transforms **Rule Applications**. This extra report came from needing to show researchers which records cleaning removed and why.

## Limits & What Was Left Out

Range heuristics (`10834-0`, `2885-2`) may misclassify extreme true values (audited separately). Unrecognized categoricals (2,144) are dropped to exclude unvalidated free text; non-metformin code-only drugs lack full RxNorm lookup (scoped to `860975`). Pseudonyms and shifted dates remain linkable; keep files private behind the API. Auth, query logs, and rate limiting were omitted for this local prototype.

## Differencing Defenses

Suppression (`<10`) stops direct disclosure, not differencing (`Diabetes − (Diabetes AND metformin) = 1`). Production needs differential privacy noise with a cumulative budget, query-history difference checks, authenticated rate limits, and approved templates.

## AI Log

- **Codex:** core pipeline, normalization, pseudonymization, DuckDB query, shifting, `test_pipeline.py`, `README.md`, core fixes.
- **Antigravity:** `crosscheck.py`, `api.py`, `report.py`, `test_independent.py`, `test_break_it.py`, `ADDING_A_QUERY.md`, `WRITEUP.md`, companion fixes.
- **Errors corrected:** Antigravity caught blind `10834-0` `÷10` (12,773 rows); conflicting-ID divergence; salt/brand/combo mismatches (15 `/counts` failures); `5_0`/`inf` parsing; out-of-range shifts; Unicode whitespace; missing-column nulls; uppercase `CODE`; blank salts; symlink `--out`; negated metformin. Codex caught combo collapse; blank-description `860975`; mixed-unit thresholds; conflict/Unicode-digit cancellation; invalid `STOP` erasing earliest `START`; double-counted report totals; stale `ADDING_A_QUERY.md`; test gaps (membership, singleton, strict zips, decoded DuckDB scans, ZIP collision).
- **Verification:** After merging the fixes, unshifted and date-shifted official runs both returned 66 in DuckDB and pandas, matching a third raw-SQL check; pytest: 50 passed, 0 failed.
