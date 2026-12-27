# Mini Clinical Data Platform

Build a pseudonymized DuckDB research store from four synthetic Synthea CSVs. The research question counts distinct patients who were at least 18 on their first metformin date, had Diabetes (44054006) at any time and had HbA1c (4548-4) strictly above 5.7% on a later calendar day.

Submission documents: [one-page write-up](WRITEUP.pdf) ([Markdown](WRITEUP.md)), [AI log](AI_LOG.md), and [adding a new query](ADDING_A_QUERY.md).

## Run locally

Use Python 3.12+ and the supplied MITRE Coherent Data Set (CC BY 4.0) or generated synthetic tests only. Keep all inputs and outputs outside the checkout. The complete CLI requires the companion crosscheck, report and API modules.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
read -rs -p 'Private random salt: ' CLINICAL_SALT
export CLINICAL_SALT
python -m clinical run --data ../data --out ../results --shift-dates
unset CLINICAL_SALT
python -m clinical serve --out ../results --host 127.0.0.1 --port 8000
```

Supply a high-entropy secret from a password manager and reuse it only for intended linkages. The optional --salt overrides the environment and can expose the secret in shell history or process listings. Empty or whitespace-only salts fail. Omit --shift-dates to retain calendar dates.

Point --data at the folder containing patients.csv, conditions.csv, medications.csv and observations.csv or its parent if named coherent-clinical-data-csv. Use a new or empty output directory on a local POSIX filesystem. Parent directories may be symlinks, but the output directory itself must not be a symlink. The CLI stages results privately beside the destination, then replaces the empty directory after cross-checking. The published directory has mode 0700 and files have mode 0600. Allow enough RAM for the largest table and window operations. DuckDB raw staging is in memory with spilling disabled.

Open http://127.0.0.1:8000/ for the local dashboard. The server serves clinical/web/index.html and mounts clinical/web at /static/. Specify exactly one of `--out ../results` or `--db ../results/clinical.duckdb`. Host and port default to 127.0.0.1 and 8000. Use only trusted pipeline outputs. Older outputs without dashboard.json return HTTP 503 for /api/dashboard. The /api/options endpoint lists codes and drugs seen in at least ten distinct patients. Patient counts below ten, including zero, are hidden. Operational row totals remain visible, including patient-table row counts that can reveal the size of a small dataset. The charts hide breakdowns with small complements, but published totals can still be subtracted.

Each CLI run stores the same random build ID in DuckDB's `dashboard_build` table, `dashboard.json` and `scan.json`. The dashboard endpoint merges the scan receipt only for a matching build. Mismatches return HTTP 409 and missing or legacy evidence returns 503. Counts and options remain independently available with a compatible database. Build IDs detect accidental mixing and cannot authenticate files or detect in-place edits. Options use a reviewed local vocabulary adapted from MITRE Coherent synthetic terminology (CC BY 4.0). Unknown numeric codes can appear as codes. Unreviewed drug names and other free text are excluded from suggestions. Custom filters remain available.

### Reading the quality measures

- `required_completeness` counts input rows with all required fields present after trimming, including duplicates and rows later rejected for invalid values. Medication code or description suffices. `optional_missingness` uses the same all-input denominator per table for each optional ingestion field. Absent optional columns count as entirely missing. This measures recorded presence without inferring clinical applicability. Empty denominators yield null percentages.
- Legacy `completeness` counts accepted rows with no blank source fields, including optional fields. `conversion_breakdown` counts changed labels on accepted observations, including spelling changes and removal of categorical units. A change need not rescale the number. Missing denotes no unit and Other groups unreviewed labels. HbA1c before counts include rejected rows. The exclusions list uses each excluded row's first applicable rule, including duplicate removal.
- DuckDB and pandas must agree on patient sets. The raw SQL check uses DuckDB on trimmed CSVs, shares calendar and drug helpers and compares counts only. Verification requires all three counts to agree. A second in-memory query offsets cleaned event dates in the opposite mode while retaining age at prescription. Equal counts alone do not establish identical membership.

### Publication scan

For fast scans install GCC with OpenMP support and use an output filesystem that permits running temporary executables. The CLI compiles clinical/scan.c in a private temporary directory on each run. It sends length-prefixed patterns over stdin, indexes four- and eight-byte prefixes, then compares candidate bytes exactly across overlapping blocks. GNU grep is the slower fallback when GCC is absent or a pattern is shorter than four bytes. Compilation errors abort publication. The CLI searches final staged bytes, including DuckDB, dashboard metadata and the separate success receipt. It also reads each published DuckDB table back into private temporary text files for matching against logical values. Allow space for this additional export. A match or scan error aborts publication. The receipt is staged before scanning and no serialized output is rewritten afterwards.

Patterns include the runtime salt and distinct trimmed patient IDs, first, last and maiden names, street addresses, SSNs, driver and passport identifiers, encounters and payers from the four inputs. Identifiers under four characters are skipped. Matching uses literal case-sensitive substrings. Common identifiers can collide with audit labels or binary bytes. A pass means no checked token matched. Unchecked fields, transformed or encoded strings, differing case, escaped text and indirect identifiers can escape detection. This is no guarantee of anonymity.

In a second terminal try these aggregate requests.

```bash
curl -i http://127.0.0.1:8000/research
curl -i 'http://127.0.0.1:8000/counts?condition=44054006&drug=metformin'
curl -i 'http://127.0.0.1:8000/counts?lab=4548-4&op=gt&value=5.7'
```

The general filters intersect at patient level. Only /research applies the age and event sequence rules. Counts below ten, including zero, receive HTTP 403. The pipeline compares DuckDB against a separate pandas calculation on the original files before publishing. It compares the exact sets of qualifying patient pseudonyms in memory. Any difference aborts publication without exposing identifiers. For small matching counts research.json and the console show null counts and a suppression flag.

## Inspect a run

The directory contains clinical.duckdb, four clean CSV exports, rejected.csv, audit.json, research.json, dashboard.json, scan.json and data_quality.md. The database also includes rejected and audit tables. Rejection row numbers start at one after the header. Each excluded record has one primary reason. The rejected total includes duplicate removals. Transformation counts cover accepted rows and may overlap.

- Read strings with case-insensitive headers. Trim Unicode whitespace and treat blanks as null. In audit.json and the audit table, blank_retained counts each accepted row once if any supplied CSV field was missing, empty or whitespace-only, including fields later dropped. Absent headers do not count. This rule can overlap other transformations. Keep the first exact trimmed record across all columns. Distinct records remain separate even if they normalize identically.
- Missing required columns fail the run. After duplicates, check missing required fields, then invalid required dates and invalid nonblank death dates. Clear and audit invalid optional STOP dates to preserve the first START. Audit reversed dates without dropping rows. Require ID and birth date for patients, patient and event date for clinical rows, a code for conditions and labs, a value for labs and either code or description for drugs. Quarantine every ID with distinct trimmed patient records, even when one record is incomplete or invalid, and then reject clinical rows without an accepted patient.
- Use ASCII digits for ISO calendar dates, YYYY/MM/DD and ISO timestamps with optional offsets. Validate dates and times and keep the written day. Shifts beyond years 0001–9999 abort publication. Age uses completed years before shifting, with a Feb 29 birthday advancing on March 1 in non-leap years. Later prescriptions cannot override a first start under 18.
- Match whole drug names and brands from DRUGS in clinical/drugs.py. Warfarin and Coumadin map to warfarin sodium. ProAir HFA and Ventolin HFA map to albuterol. The drug selector vocabulary includes all canonical mapping keys. Metformin takes priority in combinations because any exposure qualifies. For other products, strip NDA numbers, actuation counts, durations, bracketed brands beside ingredients, common salts, strengths and forms. Preserve ingredients separated by slashes with or without spaces in source order, e.g. donepezil / memantine. Brand-only labels outside the dictionary may remain lowercase brands. For blank descriptions only, use the ten single-ingredient RxNorm product codes in RXNORM checked against the supplied labels, including 860975 for metformin and 314076 for lisinopril. Unknown code-only drugs remain null. Audit metformin code conflicts and honor nonblank descriptions. Pandas reads the CSVs separately but shares this drug vocabulary and normalizer, so agreement cannot detect a shared mapping error. Exclude direct negations such as “without metformin” and “non-metformin”. This pattern does not interpret arbitrary clinical prose.
- Retain categorical observations only for exact, case-sensitive pairs of trimmed code and label in the fixed CATEGORIES vocabulary in clinical/pipeline.py. Emit the dictionary label with NULL units and count category_retained. Accept finite ASCII decimal numbers with optional sign and exponent. Conversion overflow is rejected separately. Unrecognized text, numeric sequences and nonfinite numbers go to non_numeric_observation. Rejections record only source table, row number and reason.
- HbA1c must be positive with %, percent or mmol/mol. Convert mmol/mol by dividing by 10.929 and adding 2.15 without rounding before comparison. Convert recognized glucose mmol/L to mg/dL, pounds or grams to kg and Fahrenheit to Celsius. For 1742-6, 6768-6 and 1920-8 assume [iU]/L and U/L denote identical enzyme activity units and emit U/L. For 33914-3 the source test description specifies indexing to 1.73 m². Assume mL/min is shorthand for mL/min/{1.73_m2} here and preserve the number. This assumption would be inappropriate for absolute filtration rates. For these codes and the two protein tests below, missing or unsupported units cause rejection. For other codes, retain only reviewed units, treat literal null as missing and reject unrecognized unit text. Check scales before comparing unfamiliar tests.
- Report globulin (10834-0) and total protein (2885-2) in g/dL. Normally divide g/L by ten. For globulin labeled g/L with a value strictly between 0 and 10, keep the number. For total protein labeled g/dL above 20, divide by ten. The audit counts these suspected source errors separately as `suspected_globulin_mislabel` and `suspected_protein_mislabel`. These thresholds reflect the supplied synthetic distributions and could misclassify genuine extreme values in another dataset.

## Privacy and testing

HMAC-SHA256 uses separate domains for patients, encounters, names, addresses and shifts. IDs use 128 bits of the digest. Optional shifts add the same nonzero offset within 365 days to every date for one patient, preserving intervals. Direct identifiers and extra columns are excluded. Condition text comes from a fixed mapping. The loader assumes standard synthetic clinical codes, units and medication labels. It cannot detect personal details deliberately embedded in those fields.

Keep the database, exports and audit files private. Pseudonyms and shifted dates can still be linked. Restrict researchers to the API. Use one app instance with a fixed database. A lock protects the check and publication of each cohort across all clients of `/counts`, `/research` and the visible patient funnel on `/api/dashboard`. HTTP 403 also applies if either set has 1–9 patients absent from the other. This covers symmetric differences of 1–9. Repeats are allowed. Visible dashboard cohorts are reserved before the first release, so exploratory queries cannot block the dashboard. The private in-memory audit keeps the last 1,024 decisions with time, route and outcome only.

The nested funnel publishes steps in order, withholding counts below 10 and any step differing by 1–9 from an earlier visible step. Equal counts are safe to repeat. A withheld final count stays hidden in verification, date-shift comparisons, research.json and the report. Both refusal reasons return HTTP 403 with the same message, `Count suppressed for privacy`.

On the supplied data the funnel remains 3,539 → 215 → 215 → 66. The diabetes, metformin and HbA1c above 5.7% intersection includes all 66 study patients plus four more. The API withholds that intersection even when requested first. HbA1c above 7% alone returns 35 in a fresh app.

Restarting clears history. Separate processes or app instances do not share it. Memory and comparison cost grow with distinct releases. Three-way combinations, refusal patterns, option availability and quality statistics can still leak information. The guard covers patient cohorts, excluding row-level quality summaries and offline artifacts. Before wider use, add access controls, persistent shared accounting, rate limits and a privacy budget for noisy releases.

Run `python -m pytest -v tests/test_pipeline.py` for the synthetic demo. It checks impossible dates, unknown patients, conflicting IDs, wrong HbA1c units, duplicate precedence, strict thresholds, date shifts, identifier leakage and suppression. Publication tests substitute controlled patient sets to exercise both success and mismatch paths. Fixture counts are unrelated to the official dataset.
