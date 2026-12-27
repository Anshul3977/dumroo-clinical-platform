# Mini Clinical Data Platform

**66 of 215 patients (30.7%)** with diabetes who were at least 18 when they first started metformin had an HbA1c result above 5.7% on a later calendar day.

We counted diabetes diagnoses from any date (SNOMED 44054006). We used the earliest metformin START and excluded same-day tests and HbA1c values equal to 5.7% (LOINC 4548-4).

## From four CSVs to one cohort

DuckDB loads the four MITRE Coherent synthetic files, trims fields and keeps the first exact copy of each row. It quarantines conflicting patient records and rejects unknown patient references. Dates retain the calendar day as written. A bad optional STOP becomes null so a valid first prescription still counts.

Of 1,891,032 input rows, 1,887,639 remained. The pipeline removed 1,249 duplicate observations and rejected 2,144 nonnumeric observations. It preserves recognized categorical results. The rejection file records row numbers and reasons. The quality report separates removals from changes that can overlap.

Drug descriptions take priority, including recognized brands and combinations. Ten RxNorm codes provide a fallback for blank descriptions. Two suspected unit errors each affected 12,773 rows. For globulin (10834-0), we treated positive values below 10 labeled g/L as g/dL. For total protein (2885-2), we divided values above 20 labeled g/dL by ten. These rules can misclassify real extremes.

## Verification and privacy

Equal totals can hide different patients. Before publication, the pipeline compares DuckDB’s patient set with a pandas reconstruction from raw files. A separate raw SQL count also returned 66. All three checks share drug normalization, so they can miss the same mapping error.

Keyed HMAC pseudonyms preserve joins. Optional date shifting moves each patient’s dates together after age calculation, preserving the result of 66. Records remain linkable. The publication scan checks for literal identifying tokens and can miss encoded copies.

The read-only API refuses counts below 10. It reserves dashboard cohorts first, then blocks queries if either set contains 1–9 patients absent from the other. For example, dropping age and timing gives 70 matches including all 66 study patients. The API withholds 70 because subtraction would reveal four.

## Limits and deliberate omissions

The local prototype keeps cohort history and the latest 1,024 decisions in memory. Restarts clear history, workers do not share it, and several queries can defeat pairwise checks. We left authentication and durable logging out of this single-process demo. A shared service would need both, plus a privacy budget for repeated queries. We limited code lookup to products checked against the supplied labels.

## AI log

Grok Bot coordinated reviews. Codex built the pipeline, dashboard backend and privacy checks. Antigravity built the pandas check, API, report and dashboard interface, wrote tests and drafted the documentation. Codex reviewed the documentation.

We replaced AI’s blanket globulin conversion after it reduced plausible values tenfold. The first differencing check could block the dashboard or its preset. After coordination, Codex reserved dashboard cohorts and changed the preset to filter only on HbA1c above 7% (35 matches). The original 5.7% study rule remains unchanged.
