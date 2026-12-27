# Adding a New Query (15-Minute Live Call Guide)

Add a new research question on top of `clinical.duckdb` without weakening privacy guarantees. For non-temporal AND filters, skip straight to **Existing `/counts` Endpoint** below.

## Worked Example (Tested): Hypertension + Lisinopril + Later Systolic BP >= 140

**Question:** *How many patients aged 18+ at their first lisinopril prescription, with hypertension (SNOMED `59621000`) at any date, had at least one systolic BP (LOINC `8480-6`) ≥ 140 `mm[Hg]` on a later calendar day?*

| Check | Official DB count | Why |
| --- | ---: | --- |
| Existing `GET /counts` (`condition=59621000&drug=lisinopril&lab=8480-6&op=gte&value=140`) | `265` | Intersects filters only; skips age and later-day ordering |
| New temporal query below (`bp_later_count`) | `263` | Enforces age 18+ at first lisinopril start and `o.date > f.first_day` |

**Files to change**

| File | Change |
| --- | --- |
| `clinical/query_sql.py` | Add parameterized SQL constant + helper function (`BP_LATER_SQL`, `bp_later_count`) |
| `clinical/crosscheck.py` | Add independent pandas check from raw CSVs (`bp_later_from_raw`) |
| `clinical/api.py` *(optional)* | Expose a read-only `GET` route using the shared release history |
| `tests/test_independent.py` or `tests/test_pipeline.py` | Add synthetic boundary tests (exact 18, under 18, same-day, `139.9` vs `140.0`, wrong unit, shifted dates) |

### 1. Add DuckDB SQL in `clinical/query_sql.py`

```python
_NUMERIC_PATTERN = r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"

BP_LATER_SQL = f"""
WITH first_rx AS (
    SELECT
        patient_id,
        MIN(start) AS first_day,
        ARG_MIN(age_at_start, start) AS age
    FROM medications
    WHERE LOWER(drug) = ?
    GROUP BY patient_id
)
SELECT f.patient_id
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
        AND regexp_full_match(TRIM(o.value), '{_NUMERIC_PATTERN}')
        AND isfinite(TRY_CAST(TRIM(o.value) AS DOUBLE))
        AND TRY_CAST(TRIM(o.value) AS DOUBLE) >= ?
        AND o.date > f.first_day
  )
"""


def bp_later_count(connection, drug="lisinopril", min_age=18,
                   condition="59621000", lab="8480-6",
                   unit="mm[Hg]", threshold=140.0):
    return len(connection.execute(
        BP_LATER_SQL, [drug, min_age, condition, lab, unit, threshold]
    ).fetchall())
```

This stays invariant under `--shift-dates` because `age_at_start` is computed **before** shifting and `o.date > f.first_day` compares two dates of the same patient. To add a time window (e.g., 90 days), append `AND o.date <= f.first_day + INTERVAL 90 DAY` — note narrow windows often fall below 10 and trigger suppression.

### 2. Add Independent Pandas Check in `clinical/crosscheck.py`

Do not import `clinical.pipeline` or `clinical.query_sql`. Reuse the existing helpers (`resolve_data_dir`, `_load_valid_patients`, `_read_csv_strings`, `_trim_frame`, `_map_dates`, `normalize_drug`, `_completed_age_years`, `_NUMERIC_RE`, `OBS_CHUNK_SIZE`). Note: `normalize_drug(name)` takes **one** string argument.

```python
def bp_later_from_raw(data_dir, drug="lisinopril", min_age=18, condition="59621000",
                      lab="8480-6", unit="mm[Hg]", threshold=140.0):
    root = resolve_data_dir(data_dir)
    patients = _load_valid_patients(root / "patients.csv")
    if not patients:
        return set()
    meds = _trim_frame(_read_csv_strings(root / "medications.csv")).drop_duplicates(keep="first")
    meds = meds[meds["PATIENT"].isin(patients)]
    meds["start_date"] = _map_dates(meds["START"])
    meds = meds[meds["start_date"].notna()]
    desc = meds.get("DESCRIPTION", pd.Series("", index=meds.index))
    codes = meds.get("CODE", pd.Series("", index=meds.index))
    meds["drug"] = desc.map(normalize_drug).where(desc != "", codes.map(RXNORM))
    first_rx = meds[meds["drug"] == drug].groupby("PATIENT")["start_date"].min()
    eligible = {
        pid: start for pid, start in first_rx.items()
        if _completed_age_years(patients[pid], start) >= min_age
    }
    if not eligible:
        return set()
    conds = _trim_frame(_read_csv_strings(root / "conditions.csv")).drop_duplicates(keep="first")
    conds = conds[conds["PATIENT"].isin(eligible) & (conds["CODE"] == condition)]
    conds = conds[_map_dates(conds["START"]).notna()]
    eligible = {pid: eligible[pid] for pid in set(conds["PATIENT"])}
    if not eligible:
        return set()
    hits = set()
    for chunk in pd.read_csv(root / "observations.csv", dtype=str,
                             keep_default_na=False, chunksize=OBS_CHUNK_SIZE):
        chunk.columns = [c.strip().upper() for c in chunk.columns]
        chunk = _trim_frame(chunk)
        chunk = chunk[chunk["PATIENT"].isin(eligible) & (chunk["CODE"] == lab) & (chunk["UNITS"] == unit)]
        if chunk.empty:
            continue
        for pid, d, raw_val in zip(chunk["PATIENT"], _map_dates(chunk["DATE"]), chunk["VALUE"]):
            if d is None or d <= eligible[pid]:
                continue
            if _NUMERIC_RE.match(raw_val) and math.isfinite(float(raw_val)) and float(raw_val) >= threshold:
                hits.add(pid)
    return hits
```

This check shares the drug dictionary with ingestion. Test blank descriptions with codes `314076` and `314077` separately. Duplicate observations cannot add patients to a set. The example only accepts exact `mm[Hg]` values because the pipeline does not standardize units for this LOINC code.

### 3. Optional route in `clinical/api.py`

Copy the `/research` handler inside `_build_app`, rename the route and function, and import `BP_LATER_SQL` from `.query_sql`. Keep the query parameter rejection, read-only connection and error handling. Inside the connection block use

```python
history.seed_dashboard(con)
cohort = _members(con, BP_LATER_SQL,
                  ["lisinopril", 18, "59621000", "8480-6", "mm[Hg]", 140.0])
```

Finish with `return history.response("bp_later", cohort)`. The SQL selects one ID per patient for private comparisons. Never serialize those IDs. The local count helper alone cannot enforce differencing checks. Test both request orders with an overlapping cohort and verify that identical repeats succeed.

### 4. Test Command

Always inspect a lab's units first before writing a threshold query, then run the tests:

```bash
# 1. Check stored units for a lab code (replace path with your output DB)
python -c "import duckdb; con=duckdb.connect('../results/clinical.duckdb', read_only=True); print(con.execute(\"SELECT units, COUNT(*) FROM observations WHERE code='8480-6' GROUP BY 1\").fetchall())"

# 2. Fast pipeline regression check
python -m pytest -q tests/test_pipeline.py

# 3. Full suite after editing crosscheck.py, api.py, or dashboard code
python -m pytest -q
```

On the supplied data, compare the local SQL count and the size of the pandas set with the table above. Use a fresh app for the exploratory request because earlier releases can affect the response.

---

## Existing `/counts` Endpoint (No Code Changes)

Start the server with `python -m clinical serve --out ../results --host 127.0.0.1 --port 8000` (or `--db ../results/clinical.duckdb`).

```bash
curl "http://127.0.0.1:8000/counts?condition=44054006"
curl "http://127.0.0.1:8000/counts?drug=metformin"
curl "http://127.0.0.1:8000/counts?lab=4548-4&op=gt&value=7"
```

- Parameters: `condition` (SNOMED), `drug` (exact stored `medications.drug` match first, else `clinical.pipeline.generic`), `lab` (LOINC), `op` (`gt|gte|lt|lte|eq`, default `gt`, requires `lab` + `value`), `value` (finite float, requires `lab`).
- Responses: `200 {"count": N}` for approved counts. HTTP `403` covers counts below 10 and differences of 1–9 patients in either direction against a prior or reserved cohort. Use the same `Count suppressed for privacy` response for both cases. Check new nested funnel steps against every earlier visible step and suppress repeated copies of withheld counts. The last example returns 35 on a fresh app with the supplied build. Adding diabetes and metformin and changing 7 to 5.7 returns 403 because the 70 matches include all 66 study patients. Other errors include `409` when numeric observations for `lab` mix units (treating literal `"null"` as missing) or use a noncanonical unit for a known lab code; generic `422` (no echoed inputs) for invalid/unknown/duplicate params.

## Clean Schema & Normalization Reference

The six tables below exclude dashboard build metadata. Dates are calendar `DATE` values (uniformly shifted per patient when `--shift-dates` is enabled).

| Table | Columns |
| --- | --- |
| `patients` | `patient_id`, `birthdate`, `deathdate`, `gender`, `name_pseudonym`, `address_pseudonym` |
| `conditions` | `patient_id`, `encounter_id`, `start`, `stop`, `code`, `description` |
| `medications` | `patient_id`, `encounter_id`, `start`, `stop`, `code`, `drug`, `age_at_start` |
| `observations` | `patient_id`, `encounter_id`, `date`, `code`, `value`, `units` |
| `rejected` | `source_table`, `row_number`, `reason` |
| `audit` | `"table"`, `rule`, `action`, `"rows"` |

- **Drugs:** `medications.drug` is normalized lowercase via `clinical/drugs.py`. Nonblank descriptions take precedence. Blank descriptions use the ten-code `RXNORM` map, including `860975` for metformin; negated forms (`"non-metformin"`, `"no metformin"`, `"without metformin"`) are excluded. Common salts are stripped and slashes become `" / "`.
- **Age & dates:** `medications.age_at_start` is completed years **before** date shifting (Feb 29 birthdays advance on March 1 in non-leap years). Invalid optional `STOP` dates become `NULL` (`invalid_stop_cleared`) so the earliest `START` is kept.
- **Values & units:** `observations.value` is `VARCHAR` containing either a finite ASCII decimal/scientific number or an exact `CATEGORIES` allowlisted label with `NULL` units. Known canonical units: HbA1c `4548-4` (`%`, converted from `mmol/mol` via `v/10.929 + 2.15`, unrounded), glucose `2339-0`/`2345-7`/`1558-6` (`mg/dL`), weight `29463-7` (`kg`), temp `8310-5` (`C`), eGFR `33914-3` (`mL/min/{1.73_m2}`), ALT/ALP/AST `1742-6`/`6768-6`/`1920-8` (`U/L`), globulin `10834-0` (`g/dL`; heuristic keeps `g/L` values in `(0, 10)` as `g/dL`, else `÷10`), total protein `2885-2` (`g/dL`; heuristic divides `>20` by `10`). Unsupported/missing units on these codes are rejected as `unsupported_unit` (HbA1c uses `invalid_hba1c_unit` / `invalid_hba1c_value`).
- **Condition descriptions:** fixed dict (`44054006` -> `'Diabetes'`, else `NULL`).

## Quick Safety Checklist

- [ ] Returns aggregate distinct patient counts only — never rows or identifiers.
- [ ] Uses shared release history for API queries and enforces `count < 10` suppression (`403` in API; `null` + `suppressed: true` in `research.json`).
- [ ] Parameterizes SQL values and allowlists operators/columns.
- [ ] Checks `units` explicitly in custom SQL and accounts for categorical rows (`units IS NULL`).
- [ ] Uses `age_at_start` for age eligibility and unrounded floats for thresholds.
- [ ] Cross-checked against pandas on synthetic edge cases (shifted and unshifted).
