"""Independent pandas cross-check for the Dumroo Mini Clinical Data Platform.

Reads the four raw Synthea CSV files directly and independently implements
trimming, exact deduplication, date validation, conflicting-patient rejection,
unknown-patient filtering, drug normalization, HbA1c unit conversion, and the
research question count without importing the DuckDB pipeline or query_sql.
"""

from __future__ import annotations

import datetime as dt
import math
import pathlib
import re
from typing import Iterable

import pandas as pd

DIABETES_CODE = "44054006"
HBA1C_CODE = "4548-4"
METFORMIN_CODE = "860975"
HBA1C_THRESHOLD = 5.7
MIN_AGE = 18
SUBFOLDER_NAME = "coherent-clinical-data-csv"
OBS_CHUNK_SIZE = 200_000

_ISO_DATE_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]+)?)?"
    r"(?:Z|[+-]([0-9]{2}):?([0-9]{2}))?)?$"
)
_SLASH_DATE_RE = re.compile(r"^([0-9]{4})/([0-9]{2})/([0-9]{2})$")
_NUMERIC_RE = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)

# Metformin and known metformin brand / combination product names.
# Combination drugs containing metformin as a component map to "metformin".
_METFORMIN_TERMS = (
    r"metformin|glucophage|riomet|fortamet|glumetza|"
    r"janumet|glucovance|actoplus|synjardy|invokamet|"
    r"xigduo|kombiglyze|jentadueto|kazano|prandimet"
)
_METFORMIN_RE = re.compile(rf"\b(?:{_METFORMIN_TERMS})\b", re.IGNORECASE)
_NEGATED_PREFIX_RE = re.compile(
    r"(?:^|[\s,;/(\[])(?:non|no|not|without|w/o)[\s-]+$",
    re.IGNORECASE,
)
_NEGATED_SUFFIX_RE = re.compile(r"^[\s-]+free\b", re.IGNORECASE)

# Shared simple generic/brand dictionary for common drugs (whole-word matching).
_COMMON_DRUG_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\blisinopril\b", re.IGNORECASE), "lisinopril"),
    (re.compile(r"\b(?:atorvastatin|lipitor)\b", re.IGNORECASE), "atorvastatin"),
    (re.compile(r"\bamlodipine\b", re.IGNORECASE), "amlodipine"),
    (re.compile(r"\b(?:insulin glargine|lantus)\b", re.IGNORECASE), "insulin glargine"),
    (re.compile(r"\bsimvastatin\b", re.IGNORECASE), "simvastatin"),
    (re.compile(r"\blosartan\b", re.IGNORECASE), "losartan"),
    (re.compile(r"\blevothyroxine\b", re.IGNORECASE), "levothyroxine"),
    (re.compile(r"\bhydrochlorothiazide\b", re.IGNORECASE), "hydrochlorothiazide"),
    (re.compile(r"\b(?:ibuprofen|advil|motrin)\b", re.IGNORECASE), "ibuprofen"),
    (re.compile(r"\b(?:acetaminophen|tylenol)\b", re.IGNORECASE), "acetaminophen"),
]

_DOSE_SUFFIX_RE = re.compile(
    r"\b(?:\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?\s*"
    r"(?:mg|mcg|g|ml|l|unit|units|iu|meq|hr|%)(?:/ml|/hr)?)\b",
    re.IGNORECASE,
)
_FORM_SUFFIX_RE = re.compile(
    r"\b(?:"
    r"extended[\s-]release|delayed[\s-]release|sustained[\s-]release|"
    r"oral|tablet|tablets|capsule|capsules|solution|suspension|"
    r"injection|injectable|syringe|pen|injector|cream|ointment|"
    r"patch|spray|drops|elixir|syrup|xr|er|dr|sr|hr|hcl|hydrochloride"
    r")\b",
    re.IGNORECASE,
)
_WS_RE = re.compile(r"\s+")


def resolve_data_dir(data_dir: str | pathlib.Path) -> pathlib.Path:
    """Resolve input folder, allowing a single coherent-clinical-data-csv child."""
    path = pathlib.Path(data_dir)
    if (path / "patients.csv").is_file():
        return path
    nested = path / SUBFOLDER_NAME
    if (nested / "patients.csv").is_file():
        return nested
    return path


def parse_calendar_date(raw: str) -> dt.date | None:
    """Parse YYYY-MM-DD, YYYY/MM/DD, or ISO timestamp keeping calendar date as written.

    Returns None for invalid or ambiguous strings (e.g. 03/04/2020 or 2023-02-29).
    Never converts timezones.
    """
    if not raw:
        return None
    m = _ISO_DATE_RE.match(raw)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = m.group(4), m.group(5), m.group(6)
        off_hh, off_mm = m.group(7), m.group(8)
        if hh is not None:
            if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                return None
            if ss is not None and not (0 <= int(ss) <= 59):
                return None
        if off_hh is not None:
            if not (0 <= int(off_hh) <= 23 and 0 <= int(off_mm) <= 59):
                return None
        try:
            return dt.date(year, month, day)
        except ValueError:
            return None

    m = _SLASH_DATE_RE.match(raw)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return dt.date(year, month, day)
        except ValueError:
            return None

    return None


def _map_dates(series: pd.Series) -> pd.Series:
    """Parse a string Series into Python date objects (or None) using unique values."""
    unique_vals = series.unique()
    lookup = {v: parse_calendar_date(v) if v != "" else None for v in unique_vals}
    return series.map(lookup)


def _trim_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize header names (strip + upper) and trim all string field values."""
    df = df.copy()
    df.columns = [str(c).strip().upper() for c in df.columns]
    for col in df.columns:
        df[col] = df[col].astype(str).str.strip()
    return df


def _require_columns(df: pd.DataFrame, required: Iterable[str], table: str) -> None:
    missing = [col for col in required if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s) in {table}: {', '.join(missing)}")


def _is_metformin_text(text: str) -> bool:
    """Return True if text mentions metformin (or an alias) without negation."""
    for match in _METFORMIN_RE.finditer(text):
        prefix = text[: match.start()]
        suffix = text[match.end() :]
        if _NEGATED_PREFIX_RE.search(prefix) or _NEGATED_SUFFIX_RE.search(suffix):
            continue
        return True
    return False


def normalize_drug(name: str) -> str:
    """Normalize a medication description to a lowercase generic drug name."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    if _is_metformin_text(cleaned):
        return "metformin"
    for pattern, generic in _COMMON_DRUG_PATTERNS:
        if pattern.search(cleaned):
            return generic
    lowered = cleaned.lower()
    lowered = _DOSE_SUFFIX_RE.sub(" ", lowered)
    lowered = _FORM_SUFFIX_RE.sub(" ", lowered)
    lowered = re.sub(r"[\[\](),/]+", " ", lowered)
    lowered = _WS_RE.sub(" ", lowered).strip(" -.")
    return lowered or cleaned.lower()


def _parse_positive_finite_float(raw: str) -> float | None:
    if not raw or not _NUMERIC_RE.match(raw):
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def convert_hba1c_to_percent(raw_value: str, raw_unit: str) -> float | None:
    """Validate and convert an HbA1c (LOINC 4548-4) measurement to unrounded %.

    Accepts '%' / 'percent' unchanged and converts 'mmol/mol' via
    pct = mmol/mol / 10.929 + 2.15. Any other or blank unit, or any nonnumeric,
    NaN, infinite, or nonpositive value returns None.
    """
    unit = raw_unit.strip().lower()
    if unit not in {"%", "percent", "mmol/mol"}:
        return None
    value = _parse_positive_finite_float(raw_value.strip())
    if value is None:
        return None
    if unit == "mmol/mol":
        converted = value / 10.929 + 2.15
        if not math.isfinite(converted) or converted <= 0.0:
            return None
        return converted
    return value


def _completed_age_years(birth: dt.date, on_date: dt.date) -> int:
    """Completed years of age on calendar date `on_date`."""
    return (on_date.year - birth.year) - (
        1 if (on_date.month, on_date.day) < (birth.month, birth.day) else 0
    )


def _read_csv_strings(path: pathlib.Path) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"Required input file not found: {path.name}")
    return pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
        na_filter=False,
        encoding="utf-8-sig",
    )


def _load_valid_patients(path: pathlib.Path) -> dict[str, dt.date]:
    """Return mapping patient_id -> birthdate for accepted patients only."""
    df = _trim_frame(_read_csv_strings(path))
    _require_columns(df, ("ID", "BIRTHDATE"), "patients.csv")
    if df.empty:
        return {}

    # Exact deduplication across trimmed columns first.
    df = df.drop_duplicates(keep="first")

    # Quarantine ALL rows for any nonblank ID with 2+ distinct rows, even if a
    # sibling row has a missing required field or invalid date.
    nonblank_ids = df.loc[df["ID"] != "", "ID"]
    id_counts = nonblank_ids.value_counts()
    conflicting_ids = set(id_counts[id_counts > 1].index)
    if conflicting_ids:
        df = df.loc[~df["ID"].isin(conflicting_ids)]
    if df.empty:
        return {}

    has_required = (df["ID"] != "") & (df["BIRTHDATE"] != "")
    df = df.loc[has_required]
    if df.empty:
        return {}

    birth_dates = _map_dates(df["BIRTHDATE"])
    valid_mask = birth_dates.notna()

    if "DEATHDATE" in df.columns:
        death_raw = df["DEATHDATE"]
        death_parsed = _map_dates(death_raw)
        valid_mask &= (death_raw == "") | death_parsed.notna()

    df = df.loc[valid_mask].copy()
    df["_BIRTH"] = birth_dates.loc[valid_mask]
    if df.empty:
        return {}

    return dict(zip(df["ID"], df["_BIRTH"]))


def _load_diabetes_patients(
    path: pathlib.Path,
    accepted_patients: set[str],
) -> set[str]:
    """Return set of accepted patient IDs with Diabetes SNOMED 44054006 at any date."""
    df = _trim_frame(_read_csv_strings(path))
    _require_columns(df, ("START", "PATIENT", "CODE"), "conditions.csv")
    if df.empty or not accepted_patients:
        return set()

    df = df.drop_duplicates(keep="first")

    # Fast pre-filter on required fields + code after checking exact duplicates
    has_required = (df["START"] != "") & (df["PATIENT"] != "") & (df["CODE"] != "")
    df = df.loc[has_required & (df["CODE"] == DIABETES_CODE)]
    if df.empty:
        return set()

    start_dates = _map_dates(df["START"])
    # Optional STOP dates that are invalid are cleared to NULL rather than
    # dropping rows with a valid START date.
    valid_mask = start_dates.notna() & df["PATIENT"].isin(accepted_patients)
    return set(df.loc[valid_mask, "PATIENT"])


def _load_first_metformin_dates(
    path: pathlib.Path,
    accepted_patients: set[str],
) -> dict[str, dt.date]:
    """Return patient_id -> earliest valid START date of any accepted metformin row."""
    df = _trim_frame(_read_csv_strings(path))
    _require_columns(df, ("START", "PATIENT"), "medications.csv")
    has_code_col = "CODE" in df.columns
    has_desc_col = "DESCRIPTION" in df.columns
    if not (has_code_col or has_desc_col):
        raise ValueError(
            "Missing required column(s) in medications.csv: CODE or DESCRIPTION"
        )
    if df.empty or not accepted_patients:
        return {}

    # Exact duplicate removal does not alter min(START), keep for consistency.
    df = df.drop_duplicates(keep="first")

    code_series = df["CODE"] if has_code_col else pd.Series("", index=df.index)
    desc_series = df["DESCRIPTION"] if has_desc_col else pd.Series("", index=df.index)

    has_required = (
        (df["START"] != "")
        & (df["PATIENT"] != "")
        & ((code_series != "") | (desc_series != ""))
    )
    df = df.loc[has_required]
    if df.empty:
        return {}

    code_series = df["CODE"] if has_code_col else pd.Series("", index=df.index)
    desc_series = df["DESCRIPTION"] if has_desc_col else pd.Series("", index=df.index)

    # Use description when nonblank; fall back to RxNorm CODE 860975 only when
    # description is blank.
    unique_descs = desc_series.unique()
    metformin_descs = {
        d for d in unique_descs if d != "" and normalize_drug(d) == "metformin"
    }
    is_metformin = (
        (desc_series != "") & desc_series.isin(metformin_descs)
    ) | (
        (desc_series == "") & (code_series == METFORMIN_CODE)
    )
    df = df.loc[is_metformin]
    if df.empty:
        return {}

    start_dates = _map_dates(df["START"])
    # Optional STOP dates that are invalid are cleared to NULL rather than
    # dropping rows with a valid START date (preserving earliest START).
    valid_mask = start_dates.notna() & df["PATIENT"].isin(accepted_patients)
    if not valid_mask.any():
        return {}

    result: dict[str, dt.date] = {}
    for patient_id, start_date in zip(
        df.loc[valid_mask, "PATIENT"], start_dates.loc[valid_mask]
    ):
        prev = result.get(patient_id)
        if prev is None or start_date < prev:
            result[patient_id] = start_date
    return result


def _matching_hba1c_patients(
    path: pathlib.Path,
    eligible_first_dates: dict[str, dt.date],
) -> set[str]:
    """Stream observations.csv and return original IDs of eligible patients with
    HbA1c > 5.7% on a strictly later calendar day than their first metformin date.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Required input file not found: {path.name}")
    if not eligible_first_dates:
        return set()

    matched_patients: set[str] = set()
    reader = pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
        na_filter=False,
        encoding="utf-8-sig",
        chunksize=OBS_CHUNK_SIZE,
    )

    header_checked = False
    remaining_candidates = set(eligible_first_dates.keys())

    for chunk in reader:
        chunk = _trim_frame(chunk)
        if not header_checked:
            _require_columns(
                chunk, ("DATE", "PATIENT", "CODE", "VALUE"), "observations.csv"
            )
            header_checked = True
        if chunk.empty or not remaining_candidates:
            continue

        # Only rows for remaining eligible patients with LOINC 4548-4 can change the count.
        subset = chunk.loc[
            (chunk["CODE"] == HBA1C_CODE)
            & (chunk["DATE"] != "")
            & (chunk["PATIENT"] != "")
            & (chunk["VALUE"] != "")
            & chunk["PATIENT"].isin(remaining_candidates)
        ]
        if subset.empty:
            continue

        if "UNITS" not in subset.columns:
            # Blank/missing unit must reject HbA1c rows.
            continue

        dates = _map_dates(subset["DATE"])
        valid_date_mask = dates.notna()
        if not valid_date_mask.any():
            continue

        subset = subset.loc[valid_date_mask]
        dates = dates.loc[valid_date_mask]

        for patient_id, obs_date, raw_val, raw_unit in zip(
            subset["PATIENT"], dates, subset["VALUE"], subset["UNITS"]
        ):
            if patient_id in matched_patients:
                continue
            first_date = eligible_first_dates[patient_id]
            if obs_date <= first_date:
                continue
            pct = convert_hba1c_to_percent(raw_val, raw_unit)
            if pct is not None and pct > HBA1C_THRESHOLD:
                matched_patients.add(patient_id)
                remaining_candidates.discard(patient_id)

    if not header_checked:
        # File had header only (0 data rows); verify required columns exist.
        empty_df = _trim_frame(_read_csv_strings(path))
        _require_columns(
            empty_df, ("DATE", "PATIENT", "CODE", "VALUE"), "observations.csv"
        )

    return matched_patients


def cohort_from_raw(data_dir: str | pathlib.Path) -> set[str]:
    """Independently compute the set of original patient IDs qualifying for the
    research question from raw Synthea CSV files.

    Qualifying patients:
      1. Were aged 18 or older (completed years) at their earliest valid metformin START.
      2. Have Diabetes SNOMED 44054006 at any date.
      3. Have at least one valid HbA1c (LOINC 4548-4) strictly above 5.7% (unrounded)
         on a strictly later calendar day than their first metformin START.
    """
    resolved = resolve_data_dir(data_dir)
    patients_path = resolved / "patients.csv"
    conditions_path = resolved / "conditions.csv"
    medications_path = resolved / "medications.csv"
    observations_path = resolved / "observations.csv"

    # Fail fast if any required CSV is missing.
    for path in (patients_path, conditions_path, medications_path, observations_path):
        if not path.is_file():
            raise FileNotFoundError(f"Required input file not found: {path.name}")

    valid_patients = _load_valid_patients(patients_path)
    if not valid_patients:
        return set()
    accepted_ids = set(valid_patients.keys())

    diabetes_ids = _load_diabetes_patients(conditions_path, accepted_ids)
    if not diabetes_ids:
        return set()

    first_metformin = _load_first_metformin_dates(medications_path, diabetes_ids)
    if not first_metformin:
        return set()

    eligible_first_dates = {
        pid: start_date
        for pid, start_date in first_metformin.items()
        if _completed_age_years(valid_patients[pid], start_date) >= MIN_AGE
    }
    if not eligible_first_dates:
        return set()

    return _matching_hba1c_patients(observations_path, eligible_first_dates)


def count_from_raw(data_dir: str | pathlib.Path) -> int:
    """Independently compute the research question count from raw Synthea CSV files."""
    return len(cohort_from_raw(data_dir))
