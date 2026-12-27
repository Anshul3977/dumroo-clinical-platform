# Mini Clinical Data Platform — Design Write-Up

## Architecture & Design

This platform turns four synthetic Synthea CSVs (`patients`, `conditions`, `medications`, `observations`) into a pseudonymized DuckDB store, clean CSV exports, `rejected.csv`, `audit.json`, `research.json`, `data_quality.md`, and a FastAPI count service.

- **Cleaning & DuckDB (`clinical/pipeline.py`, `clinical/query_sql.py`):** CSVs load as strings with case-insensitive headers in in-memory DuckDB (spilling disabled), keeping raw identifiers off output storage. Exact trimmed duplicates retain their first row (1,249 removed). Excluded rows get one primary reason (`duplicate`, `missing_required_field`, `invalid_date`, `conflicting_patient_id`, `unknown_patient`, or lab checks). Dates preserve written calendar days without timezone conversion and reject impossible dates (e.g., `2023-02-29`). Conflicting patient IDs quarantine all matching rows.
- **Normalization & categoricals:** Drug normalization uses `DRUGS`, prioritizing metformin in combinations; otherwise it strips NDA numbers, actuation counts, durations, bracketed brands, salts, strengths, and forms while keeping spaced-slash ingredients. Exact, case-sensitive `(code, label)` pairs in `CATEGORIES` are retained with `NULL` units (106,164 retained); 2,144 unrecognized nonnumeric observations are rejected and logged with table, row number, and reason only. HbA1c (`4548-4`) accepts `%`/`percent` or converts `mmol/mol` (`mmol/mol / 10.929 + 2.15`, unrounded). Other unit normalization covers glucose (`mmol/L` to `mg/dL`), weight (pounds to `kg`), temperature (Fahrenheit to Celsius), and five multi-unit lab codes: `10834-0` (`g/L` to `g/dL`, ÷10), `1742-6`/`6768-6`/`1920-8` (`[iU]/L` to `U/L`), and `33914-3` (`mL/min` to `mL/min/{1.73_m2}`, preserving values per source description).
- **Privacy & shifting:** Domain-separated, secret-salted HMAC-SHA256 pseudonymizes patients, encounters, names, addresses, and shifts (128-bit IDs), dropping unallowlisted columns. Condition text uses a fixed mapping (`44054006` -> `Diabetes`, else `NULL`). Optional `--shift-dates` adds a constant nonzero per-patient offset within 365 days across all tables after computing `medications.age_at_start`.
- **Verification & serving:** `clinical/crosscheck.py` re-implements parsing, normalization, and the research query in pandas from raw CSVs without DuckDB; mismatches abort publication. Unshifted and date-shifted official runs both returned **66** in DuckDB and **66** in pandas. `clinical/api.py` opens DuckDB read-only per request, parameterizes SQL, restricts query keys, returns generic HTTP 422 errors, and suppresses counts below 10 (HTTP 403). `clinical/report.py` generates aggregate-only `data_quality.md`. The data-quality report came from the need to show researchers which records were lost during cleaning and why.

## Limits & What Was Left Out

- **Dropped/unmapped values:** Unrecognized categorical text is dropped (2,144 rejected). Numeric-only drug codes need RxNorm lookup; some brand-only drug labels outside `DRUGS` remain lowercase brands. Other non-HbA1c units pass through unchecked.
- **Pseudonymization is not full anonymization:** Pseudonyms and shifted dates remain linkable, and personal details embedded in clinical fields cannot be detected. Keep outputs private and restrict researchers to the API.
- **No production auth:** Authentication, persistent query logs, and rate limiting were omitted.

## Differencing Defenses

Small-cell suppression (<10) prevents direct disclosure but not differencing (e.g., `count(Diabetes) - count(Diabetes AND metformin) = 1`). Production needs differential privacy noise with a cumulative budget, cohort-difference checks across query history, authenticated rate-limited access with anomaly detection, and approved query templates.

## AI Log

- **Codex:** Ingestion, normalization, pseudonymization, DuckDB query, date shifting, `tests/test_pipeline.py`, `README.md`, and follow-up fixes (categorical retention, five multi-unit lab codes, drug normalization).
- **Antigravity (Gemini):** `clinical/crosscheck.py`, `clinical/api.py`, `clinical/report.py`, `tests/test_independent.py`, `tests/test_break_it.py`, `ADDING_A_QUERY.md`, and `WRITEUP.md`.
- **Final checks:** Unshifted and date-shifted runs returned **66** (DuckDB and pandas); `pytest`: **41 passed, 0 failed**.
