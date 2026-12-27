# Detailed AI Usage Log — Dumroo Mini Clinical Data Platform

This log covers the initial build, dashboard reviews, privacy and drug mapping changes, and documentation review on 27 December 2026. Historical test results refer to the versions tested.

## 1. Roles & Coordination

| Tool / Agent | Responsibilities |
| --- | --- |
| **Grok Bot** | Coordinated the workflow end-to-end: decomposed tasks, routed cross-reviews between Codex and Antigravity, sequenced four rounds of dashboard critique and revision, triggered the privacy-scan performance pass, and tracked verification and documentation updates. |
| **Codex** | Built the core ingestion/normalization/pseudonymization pipeline (`clinical/pipeline.py`, `clinical/query_sql.py`, `clinical/__main__.py`), `tests/test_pipeline.py`, and `README.md`. Cross-reviewed Antigravity's companion code. Built the dashboard backend (`clinical/dashboard.py`, `clinical/terminology.py`, `clinical/scan.c`, `/api/dashboard`, `/api/options`, build IDs, `tests/test_dashboard.py`). Critiqued the dashboard design and integration across four rounds (`critique1.md`–`critique4.md`). Optimized the publication privacy scan (`scan.c`). |
| **Antigravity (Gemini)** | Built the independent pandas cross-check (`clinical/crosscheck.py`), FastAPI count service (`clinical/api.py`), aggregate data-quality report (`clinical/report.py`), `tests/test_independent.py`, `tests/test_break_it.py`, and initial `ADDING_A_QUERY.md` and `WRITEUP.md`. Cross-reviewed Codex's core pipeline. Built and iteratively revised the static local dashboard frontend (`clinical/web/`). Rewrote `WRITEUP.md`/`WRITEUP.pdf`, `AI_LOG.md`, and `ADDING_A_QUERY.md`. |
| **VHS + ffmpeg** | Recorded the silent 1920×1080 demo video (`demo.mp4`, 226 s, recorded in `log.csv`). |

## 2. Project Timeline (27 December 2026)

1. **Initial platform build (`536e736`).** Codex and Antigravity produced the 16-file platform turning the four synthetic Synthea CSVs (`1,891,032` rows) into a pseudonymized DuckDB store, clean CSVs, `rejected.csv`, `audit.json`, `research.json`, `data_quality.md`, and a FastAPI count service. Both engines returned `66`; a third raw-SQL check also returned `66`. Local pytest passed `41` tests; an initial fresh clone had `40 passed, 1 failed` due to an intermittent ZIP-code collision in the privacy test.
2. **Cross-review & fixes (`e000fc2`).** Antigravity reviewed core code and Codex reviewed companion code. Each tool fixed defects in its own modules, added regression tests, and updated docs. Fresh clone verification passed `50` tests, returning `66` unshifted and date-shifted across DuckDB, pandas, and raw SQL. Pushed to a private GitHub repository after scanning git objects for salts, patient identifiers, and secrets (`2` commits, `28` blobs, zero matches).
3. **Local dashboard split (`daffdf1`).** Codex implemented the backend metadata/verification/terminology APIs, build IDs, and staged publication scan. Antigravity implemented the zero-dependency static frontend under `clinical/web/` (`index.html`, `styles.css`, `charts.js`, `app.js`, `favicon.svg`).
4. **Dashboard critique & revision cycles (`critique1.md`–`critique4.md`).** Codex critiqued rendered Playwright screenshots (`1920×1080` and `1366×768`) and source code across four rounds; Antigravity revised `clinical/web/` after rounds 1–3, and Codex made final backend integration fixes in round 4.
5. **Privacy-scan optimization (`codex-perf-result.md`).** Codex profiled and replaced the slow GNU `grep` scan (`~96 s` overall, `77.5 s` scanning) with a compiled C/OpenMP matcher (`clinical/scan.c`), retaining GNU `grep` as fallback when GCC is absent or patterns are shorter than 4 bytes. Official `--shift-dates` wall time fell to **`24.118 s`** (`3.017 s` for `dashboard.scan`, including logical table exports and compilation). An earlier plain CLI run with system `cc` took `21.754 s`. A `ripgrep` trial took `28.823 s` and was not adopted.
6. **Documentation & demo.** VHS + ffmpeg recorded the 226-second demo video. This documentation pass converted `WRITEUP.md` into a readable single-page A4 `WRITEUP.pdf`, expanded `AI_LOG.md`, and added a tested live-call worked example to `ADDING_A_QUERY.md`.

7. **Differencing and medication coverage.** Codex expanded brand and combination mappings and added a ten-code RxNorm fallback for blank descriptions. The API now compares patient sets in both directions under a lock. It keeps the last 1,024 decisions (time, route and outcome) separately from cohort membership history.
8. **Dashboard regression and fix.** The first version made access depend on request order. Releasing the 70 exploratory matches first blocked the dashboard and research result. Opening the dashboard first blocked the original preset because only four patients separated the sets. After coordination, Codex reserved visible dashboard cohorts before exploratory releases and switched the supported preset to HbA1c above 7% (35). The exploratory 5.7% request still returns 403. Codex tested both orders with FastAPI TestClient.
9. **Documentation review.** Antigravity wrote the submission documents. Codex reviewed them against the updated implementation, checked both lab adjustment counts against the raw observations, updated the query example and regenerated the one-page PDF.

## 3. What AI Got Wrong (Errors Caught & Fixed)

### A. Core Pipeline, Normalization & Privacy
- **Blind globulin unit conversion (`10834-0`).** Initial code blindly divided `g/L` by `10`, corrupting **`12,773`** official rows that were already in the `g/dL` range. Replaced with an audited heuristic (`0 < v < 10` kept as `g/dL`, else `÷10`) and a matching audited heuristic for total protein (`2885-2`, `>20 g/dL` `÷10`, `12,773` rows).
- **Metformin matching defects.** Negated phrases (`"non-metformin"`, `"without metformin"`) falsely matched as metformin; blank-description RxNorm `860975` was missed. Fixed both, with conflicting nonblank descriptions audited (`metformin_code_conflict`).
- **Invalid optional `STOP` dates.** Rejecting an entire row for a bad optional `STOP` date could erase a valid earliest `START` date and alter age eligibility. Fixed to clear optional `STOP` to `NULL` and audit `invalid_stop_cleared`.
- **Edge-case parsing & divergence.** Conflicting patient IDs, Unicode digits, Unicode whitespace, underscore numbers (`5_0`), nonfinite floats (`inf`), and conversion overflow caused inconsistencies or wrong acceptance. Tightened to ASCII numeric/date validation and matching conflict rules across DuckDB and pandas.
- **Boundary & security gaps.** Missing required columns could silently yield nulls; output column `CODE` was uppercase; date shifts could leave years `0001–9999`; whitespace-only salts were accepted; symlink `--out` paths were allowed; unknown unit text was unrestricted. All fixed with validation errors.

### B. Query API, Verification & Report
- **Drug normalization mismatch on `/counts`.** `15` of `140` official stored drug names normalized differently between ingestion and API (e.g., `acetaminophen / oxycodone` collapsed and returned `1,678` instead of `386`). Fixed by matching exact stored `medications.drug` values first, then falling back to `clinical.pipeline.generic`, plus stripping salts for `losartan` and `levothyroxine`.
- **Cross-unit lab thresholds.** Threshold queries on `/counts` could silently mix incompatible units. Ingestion now rejects unsupported/missing units on known labs (`unsupported_unit`, treating literal `"null"` as missing), and `/counts` returns HTTP `409` on mixed or noncanonical units.
- **Count-only cross-check.** Comparing scalar counts between DuckDB and pandas could let two errors cancel out. Changed `pipeline.py` to compare full HMAC pseudonym sets in memory before publishing.
- **Double-counted report totals & stale docs.** `report.py` risked summing overlapping transformation counts as distinct rows; relabeled as **Rule Applications**. `ADDING_A_QUERY.md` had stale schema/unit descriptions that were corrected.
- **Test gaps & flaky ZIP check.** Cross-review caught missing tests for membership comparison, singletons, strict ZIP handling, and decoded DuckDB scans. An intermittent test failure occurred when short numeric ZIP codes coincidentally appeared inside random hex pseudonyms; fixed in the test and flagged again in one perf run on a synthetic ZIP substring inside a longer hex string (whose assertion was left unchanged per `codex-perf-result.md`).

### C. Dashboard Design & Frontend (`critique1.md`–`critique4.md`)
- **Round 1 (`critique1.md` → `agy2-result.md`):**
  - Stock admin-panel look with 6,283 px vertical scroll (3,338 px on Pipeline alone, 2,600 px in one audit table). Replaced with a warm-paper editorial layout, locally bundled fonts (`Fraunces`, `Manrope`, `IBM Plex Mono`, 404 KB, zero external requests), six hash-routed chapters fitting 1–1.2 screens, a custom lineage SVG flow, and a collapsed audit table.
  - Misleading patient "completeness" (`4 / 3,539` rows with no blanks, styled with warning colors). Renamed to neutral **"Rows with no blank fields"** and added API support for `required_completeness` and `optional_missingness`.
  - Overstated **"three independent engines"** claim. Corrected to clarify DuckDB and pandas match **patient sets**, while raw SQL also uses DuckDB, shares helpers, and checks **counts only**.
  - Overstated scan claim and side-effect bug (`dashboard.json` rewritten after scanning; promotion proceeded on failed status). Narrowed copy to **"No checked tokens matched"**, separated `scan.json`, scanned logical DuckDB exports, and blocked publication on hits/errors.
  - Square-root funnel widths made `215 / 3,539` (`6.1%`) look like ~25%. Replaced with linear strips and explicit retention rates.
  - Stale-response race in `app.js` where empty resets returned before aborting in-flight requests. Fixed by cancelling timers, aborting fetches, advancing `lastRequestId`, and re-checking after JSON parsing.
  - Sidecar `dashboard.json` could drift from the configured database. Bound `dashboard.json`, `scan.json`, and DuckDB `dashboard_build` with a shared build ID (HTTP `409` on mismatch, `503` on missing legacy metadata).
- **Round 2 (`critique2.md` → `agy3-result.md`):**
  - Oversized `92 px` numeral beside a `40 px` headline left an empty hole; Overview jumped straight from `3,539` patients to `215` dots without explaining the selection; Cohort dot grid used a different column count from Overview. Placed the numeral inline inside the `h1`, added **"215 with diabetes · age 18+ at first metformin"**, and standardized both views on a shared 25-column dot matrix with 5-column gaps (explicitly labeled when scaled above 400 marks).
  - Supported `/counts` query returned `70` with the comparison caveat buried below SQL boilerplate. Led directly with **"70 patients matched these filters"** and **"The study found 66. This query skips the age and later-day requirements."**
  - Preset lookup fell back to partial name matches, and every HTTP `403` was treated as suppression. Required exact option codes (`Preset unavailable` otherwise) and distinguished suppression `403` from generic access denials.
  - Legend color inversion (rust meant removed in the bar, rejected in the badge). Standardized **rust = rejected**, **slate = removed** across all views.
  - `86,502` unit changes looked like rescaling; split into **`56,477` mapped to Missing** (including literal `"null"`) vs **`30,025` other unit changes**. Moved the scan receipt to lead Privacy and renamed `"Shipped"` to `"In use"`.
- **Round 3 (`critique3.md` → `agy4-result.md`):**
  - `"Rows → patients"` nearly touched `"distinct patients"`; moved below the dashed break.
  - Hero `66` lost dominance; bumped to `72 / 44 px` (desktop) and `56 / 36 px` (laptop).
  - `"0.1% complete"` suffix misled viewers; removed `"complete"` and added `"Includes optional fields"` up front.
  - `"Eligible patients"` referred to `66` on Pipeline and `215` on Cohort; relabeled Query stage to `"Patients meeting the HbA1c criterion"`.
  - Bumped smallest laptop SVG labels (`12.4 px` rendered) to `>= 13.5 px`.
- **Round 4 (`critique4.md`):**
  - Running server still served stale `dashboard.json` saying `"Eligible patients"` until refreshed; Codex updated the backend Query description and added a regression test.
  - Overview/Cohort breakdowns could reveal complements of `0–9` via subtraction; hidden when suppressed or small.
  - Date-shift cards assessed modes together rather than independently; reversed-date labels clarified to **"flagged"** (rows are retained).
  - Flagged missing font license notices in the earlier working checkout; commit `daffdf1` bundled `OFL-fraunces.txt`, `OFL-ibmplexmono.txt`, and `OFL-manrope.txt` alongside the font binaries.

## 4. What Was Rejected

Only decisions directly recorded in the project logs are listed below:

- **Three false-positive findings from cross-review were rejected after verification:**
  1. Claim that DuckDB `read_csv` coerced literal `"null"`/`"NA"` strings to SQL `NULL` — rejected (`all_varchar=true` preserved them as strings).
  2. Claim that temporary tables (`categories`, `identities`) leaked into `clinical.duckdb` — rejected (`SHOW ALL TABLES` confirmed only expected tables existed).
  3. Claim that `non_numeric_observation` accepted `'NaN'`, `'inf'`, `'-inf'`, `'1e309'`, or `'0x10'` — rejected (all were properly rejected).
- **`ripgrep` for the publication privacy scan (`codex-perf-result.md`):** trialed at `28.823 s` total wall time and not adopted; the compiled C/OpenMP matcher (`clinical/scan.c`) was faster (`21.754 s` plain / `24.118 s` with `--shift-dates` wrapper) and verified with 100 randomized comparisons against Python byte-substring matching.

## 5. Verification & Remaining Limitations

- **Final counts (official synthetic dataset):** `66` qualifying patients across DuckDB, pandas, and raw SQL, both unshifted and date-shifted; `1,891,032` input → `1,887,639` accepted (`1,249` duplicates removed, `2,144` non-numeric rejected); `106,164` categoricals retained; `12,773` heuristic adjustments each for globulin and total protein; `244,977` tokens checked across `11` files and `7` logical tables with `0` hits.
- **Recorded regression run.** Codex reported 66 passing tests and one Starlette deprecation warning after the dashboard fix. The request-order checks used TestClient without a browser.
- **Cross-review.** Antigravity reviewed the new code and found that warfarin and Coumadin did not match warfarin sodium, that the dashboard funnel itself could reveal small differences, and that distinct refusal messages leaked information. Codex fixed these issues. The final full suite passed 70 tests with one Starlette deprecation warning, and a browser check confirmed the dashboard and all three query presets at desktop and laptop widths.
- **Limits.** Pairwise checks can miss inference across several releases. History resets on restart and is private to each app instance. There is no authentication, rate limiting or persistent query log. The verification paths share drug normalization. Literal scanning cannot rule out encoded leaks.
