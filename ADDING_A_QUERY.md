# Adding a New Query

This guide explains how to answer a new research question on top of the clean
DuckDB database (`clinical.duckdb`) while keeping privacy guarantees intact.

## Clean Schema Reference

All clean tables use lowercase column names. Dates are DuckDB `DATE` values
(shifted uniformly per patient when `--shift-dates` is enabled).

| Table | Columns |
| --- | --- |
| `patients` | `patient_id`, `birthdate`, `deathdate`, `gender`, `name_pseudonym`, `address_pseudonym` |
| `conditions` | `patient_id`, `encounter_id`, `start`, `stop`, `code`, `description` |
| `medications` | `patient_id`, `encounter_id`, `start`, `stop`, `code`, `drug`, `age_at_start` |
| `observations` | `patient_id`, `encounter_id`, `date`, `code`, `value`, `units` |
| `rejected` | `source_table`, `row_number`, `reason` |
| `audit` | `"table"`, `rule`, `action`, `"rows"` |

Key conventions from `clinical/pipeline.py`:
- `medications.drug` is normalized to a lowercase generic name using `DRUGS` and `generic(description)` (e.g., `metformin`). When `DESCRIPTION` is blank and RxNorm `CODE` is `860975`, the row maps to `metformin` (nonblank descriptions take precedence, and negated forms such as `"non-metformin"`, `"no metformin"`, and `"without metformin"` are excluded). Common salts (`losartan potassium` -> `losartan`, `levothyroxine sodium` -> `levothyroxine`) are stripped and unspaced slashes between ingredients normalize to `" / "`.
- `medications.age_at_start` is an `INTEGER` giving completed years of age **before** any date shifting (with Feb 29 birthdays advancing on March 1 in non-leap years).
- Invalid optional `STOP` dates on conditions and medications with a valid `START` retain the row with `STOP = NULL` (counted under `invalid_stop_cleared`), preserving the earliest `START`.
- `observations.value` is stored as `VARCHAR` holding **either** normalized numeric text (matching `^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$` and finite after unit conversion) **or** an exact, case-sensitive allowlisted categorical label from `CATEGORIES` stored with `NULL` units (e.g., `72166-2` -> `'Never smoker'`).
- Recognized unit conversions and canonical units in `pipeline.py`:
  - HbA1c (`4548-4`): `%` / `percent` / `mmol/mol` -> `%` (`mmol/mol / 10.929 + 2.15`, unrounded)
  - Glucose (`2339-0`, `2345-7`, `1558-6`): `mmol/L` / `mg/dL` -> `mg/dL` (`* 18.0182`)
  - Body weight (`29463-7`): `lb` / `lbs` / `[lb_av]` / `g` (if supported) / `kg` -> `kg`
  - Body temperature (`8310-5`): `F` / `°F` / `[degF]` / `C` / `°C` / `Cel` -> `C`
  - eGFR (`33914-3`): `mL/min` / `mL/min/{1.73_m2}` -> `mL/min/{1.73_m2}` (value preserved per source description)
  - Liver enzymes (`1742-6`, `6768-6`, `1920-8`): `[iU]/L` / `U/L` -> `U/L`
  - Globulin (`10834-0`): `g/L` / `g/dL` -> `g/dL` (heuristic: for `g/L` with `0 < value < 10`, retain the value and relabel `g/dL` as a suspected mislabeled source unit; otherwise divide by 10; suspected corrections are audited separately)
  - Total protein (`2885-2`): `g/dL` -> `g/dL` (heuristic: for values `> 20`, divide by 10 as suspected `g/L` mislabeled `g/dL`; audited separately)
  - Known lab codes above reject unsupported or missing units (including literal `"null"`) as `unsupported_unit` (HbA1c retains `invalid_hba1c_unit` / `invalid_hba1c_value`). Other unfamiliar lab codes pass through unit text constrained to avoid carrying free-text identifiers; always inspect `units` before comparing unfamiliar codes in custom SQL.
- Condition descriptions come from a fixed dictionary (`44054006` -> `'Diabetes'`, else `NULL`).

## Option 1: Use the Existing `/counts` Endpoint (No Code Changes)

Start the API using the CLI `serve` command defined in `clinical/__main__.py`
(runs `uvicorn` with `create_app(args.db)` and `access_log=False`):

```bash
python -m clinical serve --db ../results/clinical.duckdb --host 127.0.0.1 --port 8000
```

Query single-filter or ANDed patient-level counts by diagnosis, drug, or lab threshold:

```bash
# Patients with Diabetes (SNOMED 44054006)
curl "http://127.0.0.1:8000/counts?condition=44054006"

# Patients prescribed metformin (exact stored match first, else pipeline generic())
curl "http://127.0.0.1:8000/counts?drug=metformin"

# Patients with Diabetes AND metformin AND HbA1c > 5.7%
curl "http://127.0.0.1:8000/counts?condition=44054006&drug=metformin&lab=4548-4&op=gt&value=5.7"
```

Supported query parameters:
- `condition` — SNOMED code
- `drug` — drug name (matches an exact stored `medications.drug` value case-insensitively after trimming and collapsing whitespace; otherwise canonicalized via `clinical.pipeline.generic`, so brand aliases like `Glucophage` and `Zestril` work)
- `lab` — LOINC code
- `op` — one of `gt`, `gte`, `lt`, `lte`, `eq` (default `gt`; requires `lab` and `value`)
- `value` — finite floating-point number (requires `lab`)

Responses return `{"count": N}` when `N >= 10`, HTTP `403` (`"Count suppressed: fewer than 10 patients"`) when `N < 10`, HTTP `409` (`"Incompatible or noncanonical lab units"`) for threshold queries whose numeric observations mix multiple distinct units (treating literal `"null"` as missing) or use a noncanonical unit for a known lab code, and a generic HTTP `422` (never echoing inputs) for unknown parameters, duplicate keys, or invalid combinations. Callers cannot select or inspect `units` through `/counts`; the HTTP `409` guard prevents silent cross-scale mixing.

## Option 2: Add a Temporal or Multi-Step Research Query

For the existing research question, `clinical/query_sql.py` exports `RESEARCH_SQL` and `research_count(connection)`. Note that `clinical/api.py` also defines `_RESEARCH_SQL` directly and defensively re-checks `LOWER(TRIM(o.units)) IN ('%', 'percent')` and `isfinite(...)`.

To add a new question — for example, *adults (18+ at first lisinopril start) with hypertension (`59621000`) and systolic BP (`8480-6`) >= 140 within 90 days after starting lisinopril* — follow four steps:

### 1. Add the DuckDB Query in `clinical/query_sql.py`

Write a parameterized SQL string using `?` placeholders and DuckDB functions matching `pipeline.py` conventions:

```python
BP_FOLLOWUP_SQL = """
WITH first_rx AS (
    SELECT
        patient_id,
        MIN(start) AS first_day,
        ARG_MIN(age_at_start, start) AS age
    FROM medications
    WHERE LOWER(drug) = ?
    GROUP BY patient_id
)
SELECT COUNT(*)
FROM first_rx f
WHERE f.age >= ?
  AND EXISTS (
      SELECT 1 FROM conditions c
      WHERE c.patient_id = f.patient_id AND c.code = ?
  )
  AND EXISTS (
      SELECT 1 FROM observations o
      WHERE o.patient_id = f.patient_id
        AND o.code = ?
        AND o.units = ?
        AND isfinite(TRY_CAST(o.value AS DOUBLE))
        AND TRY_CAST(o.value AS DOUBLE) >= ?
        AND o.date > f.first_day
        AND o.date <= f.first_day + INTERVAL 90 DAY
  )
"""


def bp_followup_count(connection, drug="lisinopril", min_age=18,
                      condition="59621000", lab="8480-6", unit="mm[Hg]",
                      threshold=140.0):
    return connection.execute(
        BP_FOLLOWUP_SQL,
        [drug, min_age, condition, lab, unit, threshold],
    ).fetchone()[0]
```

This stays invariant under `--shift-dates` because `age_at_start` is computed before shifting and date intervals compare two dates of the **same** patient (so the per-patient offset cancels out).

### 2. Add an Independent Pandas Cross-Check in `clinical/crosscheck.py`

Re-implement the question directly from the raw CSVs using the existing helpers (`resolve_data_dir`, `_load_valid_patients`, `_map_dates`, `normalize_drug`, `_completed_age_years`) without importing `clinical.pipeline` or `clinical.query_sql`. Return the qualifying original patient ID set (matching the `cohort_from_raw(data_dir) -> set[str]` pattern used with `count_from_raw`) so the pipeline can compare HMAC pseudonym sets in memory before publishing.

### 3. Expose a Route in `clinical/api.py` (Optional)

Add a `GET` route inside `_build_app(...)`:
- Reject unexpected or duplicate query parameters with `_invalid_params_response()`.
- Open DuckDB read-only per request via `with _open_readonly(db_path) as con:`.
- Pass all user values via `?` placeholders and map operators through an explicit allowlist like `OP_MAP`.
- Return `_count_response(count)` so counts below 10 always return HTTP `403`.
- Catch `FileNotFoundError`, `duckdb.IOException`, and `duckdb.Error` without echoing SQL, paths, or inputs.

### 4. Add Tests

Add boundary, suppression, error-handling, and date-shift invariance tests to `tests/test_independent.py` and end-to-end CLI/API checks to `tests/test_break_it.py` (alongside core pipeline checks in `tests/test_pipeline.py`).

## Quick Safety Checklist

- [ ] Returns aggregate distinct patient counts only — never rows or identifiers.
- [ ] Enforces `count < 10` suppression (HTTP 403 in API; `null` + `suppressed: true` in `research.json`).
- [ ] Uses parameterized SQL and allowlisted operators/columns.
- [ ] Checks lab `units` explicitly in custom SQL queries (for `/counts` threshold queries, the API returns HTTP `409` on mixed or noncanonical units, though callers cannot pass a unit filter).
- [ ] Accounts for categorical rows (`units IS NULL`) when querying `observations`.
- [ ] Uses `age_at_start` for age eligibility and unrounded values for thresholds.
- [ ] Independently verified against pandas on synthetic edge cases.
