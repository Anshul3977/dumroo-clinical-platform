"""Independent tests for crosscheck, FastAPI count API, report, and break-it cases.

Uses generated synthetic fixtures only. No real patient data or salts are stored.
Integration tests invoke the core CLI lazily and skip cleanly when the core
pipeline module is not present in this working directory.
"""

from __future__ import annotations

import csv
import datetime as dt
import importlib
import importlib.util
import json
import pathlib
import subprocess
import sys

import duckdb
import pytest
from fastapi.testclient import TestClient

from clinical import api as api_module
from clinical.crosscheck import (
    cohort_from_raw,
    convert_hba1c_to_percent,
    count_from_raw,
    normalize_drug,
    parse_calendar_date,
)
from clinical.report import write_report

PATIENT_HEADERS = [
    "Id",
    "BIRTHDATE",
    "DEATHDATE",
    "SSN",
    "DRIVERS",
    "PASSPORT",
    "PREFIX",
    "FIRST",
    "LAST",
    "SUFFIX",
    "MAIDEN",
    "MARITAL",
    "RACE",
    "ETHNICITY",
    "GENDER",
    "BIRTHPLACE",
    "ADDRESS",
    "CITY",
    "STATE",
    "COUNTY",
    "FIPS",
    "ZIP",
    "LAT",
    "LON",
    "HEALTHCARE_EXPENSES",
    "HEALTHCARE_COVERAGE",
    "INCOME",
]
CONDITION_HEADERS = ["START", "STOP", "PATIENT", "ENCOUNTER", "SYSTEM", "CODE", "DESCRIPTION"]
MED_HEADERS = [
    "START",
    "STOP",
    "PATIENT",
    "PAYER",
    "ENCOUNTER",
    "CODE",
    "DESCRIPTION",
    "BASE_COST",
    "PAYER_COVERAGE",
    "DISPENSES",
    "TOTALCOST",
    "REASONCODE",
    "REASONDESCRIPTION",
]
OBS_HEADERS = [
    "DATE",
    "PATIENT",
    "ENCOUNTER",
    "CATEGORY",
    "CODE",
    "DESCRIPTION",
    "VALUE",
    "UNITS",
]


def _write_csv(path: pathlib.Path, headers: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in headers})


def _patient(pid: str, birthdate: str, deathdate: str = "", gender: str = "F") -> dict[str, str]:
    return {
        "Id": pid,
        "BIRTHDATE": birthdate,
        "DEATHDATE": deathdate,
        "SSN": f"000-00-{pid[-4:].zfill(4)}",
        "FIRST": f"SynthFirst_{pid}",
        "LAST": f"SynthLast_{pid}",
        "GENDER": gender,
        "ADDRESS": f"100 Fake St {pid}",
    }


def _cond(
    pid: str,
    start: str,
    code: str = "44054006",
    stop: str = "",
    desc: str = "Diabetes",
) -> dict[str, str]:
    return {
        "START": start,
        "STOP": stop,
        "PATIENT": pid,
        "ENCOUNTER": f"enc_{pid}",
        "SYSTEM": "http://snomed.info/sct",
        "CODE": code,
        "DESCRIPTION": desc,
    }


def _med(
    pid: str,
    start: str,
    desc: str = "Metformin hydrochloride 500 MG Oral Tablet",
    code: str = "860975",
    stop: str = "",
) -> dict[str, str]:
    return {
        "START": start,
        "STOP": stop,
        "PATIENT": pid,
        "PAYER": "payer-1",
        "ENCOUNTER": f"enc_{pid}",
        "CODE": code,
        "DESCRIPTION": desc,
    }


def _obs(
    pid: str,
    date: str,
    value: str,
    units: str = "%",
    code: str = "4548-4",
    desc: str = "Hemoglobin A1c",
) -> dict[str, str]:
    return {
        "DATE": date,
        "PATIENT": pid,
        "ENCOUNTER": f"enc_{pid}",
        "CATEGORY": "laboratory",
        "CODE": code,
        "DESCRIPTION": desc,
        "VALUE": value,
        "UNITS": units,
    }


def _build_rich_fixture(data_dir: pathlib.Path) -> int:
    """Build a synthetic cohort exercising valid, boundary, and bad-input cases.

    Returns the exact expected count of matching patients.
    """
    patients: list[dict[str, str]] = []
    conditions: list[dict[str, str]] = []
    meds: list[dict[str, str]] = []
    obs: list[dict[str, str]] = []

    expected = 0

    # --- 12 clearly valid patients covering variants & edge formats (ALL COUNT) ---
    variants = [
        ("p01", "1980-01-01", "2020-01-01", "Metformin hydrochloride", "2020-01-02", "5.8", "%"),
        ("p02", "1990-06-15", "2008-06-15", "500 MG Metformin Oral Tablet", "2008-06-16", "5.7001", "percent"),
        ("p03", "1985-03-10", "2021-03-10T23:59:59Z", "Glucophage", "2021-03-11T00:00:00Z", "6.2", "%"),
        # Timezone offset must NOT shift 2021-05-01T23:30:00-05:00 to 2021-05-02
        ("p04", "1975-01-01", "2021-05-01T23:30:00-05:00", "Glucophage XR", "2021-05-02T01:00:00+05:30", "6.0", "%"),
        ("p05", "1970-01-01", "2020/04/01", "Riomet", "2020/04/02", "6.4", "%"),
        ("p06", "1968-01-01", "2019-07-01T08:15", "Fortamet", "2019-07-02T08:15:00.123Z", "7.1", "%"),
        ("p07", "1992-01-01", "2022-02-10", "Glumetza", "2022-03-01", "6.9", "%"),
        # Combination drug containing metformin maps to "metformin"
        ("p08", "1982-01-01", "2022-01-01", "Sitagliptin / Metformin 50-500 MG Oral Tablet", "2022-01-02", "5.9", "%"),
        # mmol/mol just above 5.7%: 38.80 / 10.929 + 2.15 = 5.70018...
        ("p09", "1988-01-01", "2022-01-01", "metformin", "2022-02-01", "38.80", "mmol/mol"),
        # Diabetes diagnosed AFTER first metformin & HbA1c still counts ("at any date")
        ("p10", "1979-01-01", "2020-01-01", "metformin 850 mg", "2020-02-01", "6.1", "%"),
        # Leap-day birthday 2000-02-29: turns 18 on 2018-03-01
        ("p11", "2000-02-29", "2018-03-01", "metformin", "2018-03-02", "6.3", "%"),
        # Exact duplicate patient row (with whitespace) must NOT trigger conflict
        ("p12", "1981-02-03", "2021-01-01", "metformin", "2021-01-05", "6.5", "%"),
    ]
    for pid, bday, mstart, drug, odate, oval, ounit in variants:
        patients.append(_patient(pid, bday))
        cdate = "2024-01-01" if pid == "p10" else "2019-01-01"
        conditions.append(_cond(pid, cdate))
        meds.append(_med(pid, mstart, desc=drug))
        obs.append(_obs(pid, odate, oval, ounit))
        expected += 1

    # Duplicate exact trimmed row for p12 (must keep first, no conflict)
    patients.append(
        {
            "Id": "  p12  ",
            "BIRTHDATE": " 1981-02-03 ",
            "DEATHDATE": "",
            "SSN": "000-00-0p12",
            "FIRST": "SynthFirst_p12",
            "LAST": "SynthLast_p12",
            "GENDER": " F ",
            "ADDRESS": " 100 Fake St p12 ",
        }
    )

    # --- Excluded / Break-it cases (NONE COUNT) ---

    # p13: invalid-date row + valid row with same ID -> quarantined (Rule 1)!
    patients.append(_patient("p13", "2023-02-29"))
    patients.append(_patient("p13", "1984-05-05"))
    conditions.append(_cond("p13", "2020-01-01"))
    meds.append(_med("p13", "2020-01-01", desc="metformin"))
    obs.append(_obs("p13", "2020-01-02", "6.0", "%"))

    # x01: Age 17 on first metformin, later prescription at age 20 -> EXCLUDED
    patients.append(_patient("x01", "2000-06-15"))
    conditions.append(_cond("x01", "2018-01-01"))
    meds.append(_med("x01", "2018-06-14", desc="metformin"))
    meds.append(_med("x01", "2020-06-16", desc="metformin"))
    obs.append(_obs("x01", "2020-07-01", "7.5", "%"))

    # x02: Leap-day birthday 2000-02-29 on 2018-02-28 (age 17) -> EXCLUDED
    patients.append(_patient("x02", "2000-02-29"))
    conditions.append(_cond("x02", "2019-01-01"))
    meds.append(_med("x02", "2018-02-28", desc="metformin"))
    obs.append(_obs("x02", "2018-03-05", "6.8", "%"))

    # x03: HbA1c strictly == 5.7% -> EXCLUDED
    patients.append(_patient("x03", "1980-01-01"))
    conditions.append(_cond("x03", "2020-01-01"))
    meds.append(_med("x03", "2020-01-01", desc="metformin"))
    obs.append(_obs("x03", "2020-01-02", "5.7", "%"))

    # x04: mmol/mol unrounded just below 5.7%: 38.79 / 10.929 + 2.15 = 5.69927... -> EXCLUDED
    patients.append(_patient("x04", "1980-01-01"))
    conditions.append(_cond("x04", "2020-01-01"))
    meds.append(_med("x04", "2020-01-01", desc="metformin"))
    obs.append(_obs("x04", "2020-01-02", "38.79", "mmol/mol"))

    # x05: HbA1c on SAME calendar day (even later timestamp) -> EXCLUDED
    patients.append(_patient("x05", "1980-01-01"))
    conditions.append(_cond("x05", "2020-01-01"))
    meds.append(_med("x05", "2020-05-01T08:00:00Z", desc="metformin"))
    obs.append(_obs("x05", "2020-05-01T23:59:59Z", "8.0", "%"))

    # x06: Wrong HbA1c units (mg/dL, mmol/L, blank) -> EXCLUDED
    patients.append(_patient("x06", "1980-01-01"))
    conditions.append(_cond("x06", "2020-01-01"))
    meds.append(_med("x06", "2020-01-01", desc="metformin"))
    obs.append(_obs("x06", "2020-01-02", "6.5", "mg/dL"))
    obs.append(_obs("x06", "2020-01-03", "6.5", "mmol/L"))
    obs.append(_obs("x06", "2020-01-04", "6.5", ""))

    # x07: Nonnumeric / NaN / inf / nonpositive / underscore HbA1c -> EXCLUDED
    patients.append(_patient("x07", "1980-01-01"))
    conditions.append(_cond("x07", "2020-01-01"))
    meds.append(_med("x07", "2020-01-01", desc="metformin"))
    for day, bad_val in enumerate(["NaN", "inf", "-inf", "0", "-6.2", "high", ">7.0", "1_0"], start=2):
        obs.append(_obs("x07", f"2020-01-{day:02d}", bad_val, "%"))

    # x08: Wrong condition code (not 44054006) -> EXCLUDED
    patients.append(_patient("x08", "1980-01-01"))
    conditions.append(_cond("x08", "2020-01-01", code="44054007", desc="Other"))
    meds.append(_med("x08", "2020-01-01", desc="metformin"))
    obs.append(_obs("x08", "2020-01-02", "6.5", "%"))

    # x09: Conflicting patient rows (two different birthdates) -> BOTH rejected
    patients.append(_patient("x09", "1980-01-01"))
    patients.append(_patient("x09", "1981-01-01"))
    conditions.append(_cond("x09", "2020-01-01"))
    meds.append(_med("x09", "2020-01-01", desc="metformin"))
    obs.append(_obs("x09", "2020-01-02", "6.5", "%"))

    # x10: Unknown patient (not in patients.csv) -> EXCLUDED
    conditions.append(_cond("x10_unknown", "2020-01-01"))
    meds.append(_med("x10_unknown", "2020-01-01", desc="metformin"))
    obs.append(_obs("x10_unknown", "2020-01-02", "6.5", "%"))

    # x11: Impossible / ambiguous dates in med, condition, obs, deathdate -> EXCLUDED
    patients.append(_patient("x11a", "1980-01-01", deathdate="2023-02-29"))
    conditions.append(_cond("x11a", "2020-01-01"))
    meds.append(_med("x11a", "2020-01-01", desc="metformin"))
    obs.append(_obs("x11a", "2020-01-02", "6.5", "%"))

    # x11b: valid START with invalid optional STOP -> retained (STOP cleared to NULL) under Rule 5!
    patients.append(_patient("x11b", "1980-01-01"))
    conditions.append(_cond("x11b", "2020-01-01"))
    meds.append(_med("x11b", "2020-01-01", desc="metformin", stop="2023-04-31"))
    obs.append(_obs("x11b", "2020-01-02", "6.5", "%"))
    expected += 1

    # x11d: invalid REQUIRED START date -> EXCLUDED
    patients.append(_patient("x11d", "1980-01-01"))
    conditions.append(_cond("x11d", "2020-01-01"))
    meds.append(_med("x11d", "2023-04-31", desc="metformin"))
    obs.append(_obs("x11d", "2020-01-02", "6.5", "%"))

    patients.append(_patient("x11c", "1980-01-01"))
    conditions.append(_cond("x11c", "03/04/2020"))
    meds.append(_med("x11c", "2020-01-01", desc="metformin"))
    obs.append(_obs("x11c", "2020-01-02", "6.5", "%"))

    # x12: Non-metformin drug containing substring ("metforminoid") -> EXCLUDED
    patients.append(_patient("x12", "1980-01-01"))
    conditions.append(_cond("x12", "2020-01-01"))
    meds.append(_med("x12", "2020-01-01", desc="metforminoid experimental"))
    obs.append(_obs("x12", "2020-01-02", "6.5", "%"))

    # x13: Missing required fields -> EXCLUDED
    patients.append(_patient("x13", "1980-01-01"))
    conditions.append(_cond("x13", "2020-01-01"))
    meds.append(_med("x13", "2020-01-01", desc="", code=""))
    obs.append(_obs("x13", "2020-01-02", "6.5", "%"))

    _write_csv(data_dir / "patients.csv", PATIENT_HEADERS, patients)
    _write_csv(data_dir / "conditions.csv", CONDITION_HEADERS, conditions)
    _write_csv(data_dir / "medications.csv", MED_HEADERS, meds)
    _write_csv(data_dir / "observations.csv", OBS_HEADERS, obs)
    return expected


def _build_clean_duckdb(db_path: pathlib.Path, total_patients: int = 15) -> None:
    """Create a synthetic clean DuckDB database following the SPEC schema."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            CREATE TABLE patients (
                patient_id VARCHAR,
                birthdate DATE,
                deathdate DATE,
                gender VARCHAR,
                name_pseudonym VARCHAR,
                address_pseudonym VARCHAR
            );
            CREATE TABLE conditions (
                patient_id VARCHAR,
                encounter_id VARCHAR,
                start DATE,
                stop DATE,
                code VARCHAR,
                description VARCHAR
            );
            CREATE TABLE medications (
                patient_id VARCHAR,
                encounter_id VARCHAR,
                start DATE,
                stop DATE,
                code VARCHAR,
                drug VARCHAR,
                age_at_start INTEGER
            );
            CREATE TABLE observations (
                patient_id VARCHAR,
                encounter_id VARCHAR,
                date DATE,
                code VARCHAR,
                value VARCHAR,
                units VARCHAR
            );
            """
        )

        # Patients 0..11 (12 patients): diabetes + metformin (age >= 18) + HbA1c > 5.7 after start
        # Patients 12..13 (2 patients): diabetes + lisinopril + HbA1c = 5.5
        # Patient 14 (1 patient): rare condition 99999999 (count=1 -> must suppress!)
        for i in range(total_patients):
            pid = f"pseudo_{i:032x}"
            con.execute(
                "INSERT INTO patients VALUES (?, DATE '1980-01-01', NULL, 'F', ?, ?)",
                [pid, f"name_{i}", f"addr_{i}"],
            )
            if i < 12:
                con.execute(
                    "INSERT INTO conditions VALUES (?, ?, DATE '2020-01-01', NULL, '44054006', 'Diabetes')",
                    [pid, f"enc_{i}"],
                )
                con.execute(
                    "INSERT INTO medications VALUES (?, ?, DATE '2020-01-10', NULL, '860975', 'metformin', 40)",
                    [pid, f"enc_{i}"],
                )
                val = f"{5.8 + i * 0.1:.1f}"
                con.execute(
                    "INSERT INTO observations VALUES (?, ?, DATE '2020-02-01', '4548-4', ?, '%')",
                    [pid, f"enc_{i}", val],
                )
            elif i < 14:
                con.execute(
                    "INSERT INTO conditions VALUES (?, ?, DATE '2020-01-01', NULL, '44054006', 'Diabetes')",
                    [pid, f"enc_{i}"],
                )
                con.execute(
                    "INSERT INTO medications VALUES (?, ?, DATE '2020-01-10', NULL, '104377', 'lisinopril', 40)",
                    [pid, f"enc_{i}"],
                )
                con.execute(
                    "INSERT INTO observations VALUES (?, ?, DATE '2020-02-01', '4548-4', '5.5', '%')",
                    [pid, f"enc_{i}"],
                )
            else:
                con.execute(
                    "INSERT INTO conditions VALUES (?, ?, DATE '2020-01-01', NULL, '99999999', NULL)",
                    [pid, f"enc_{i}"],
                )
                # Underage metformin row with shifted dates to test age_at_start check
                con.execute(
                    "INSERT INTO medications VALUES (?, ?, DATE '2020-01-10', NULL, '860975', 'metformin', 17)",
                    [pid, f"enc_{i}"],
                )
                con.execute(
                    "INSERT INTO observations VALUES (?, ?, DATE '2020-02-01', '4548-4', '7.2', '%')",
                    [pid, f"enc_{i}"],
                )
                # Glucose observation for boundary test (count=1)
                con.execute(
                    "INSERT INTO observations VALUES (?, ?, DATE '2020-02-02', '2339-0', '180.0', 'mg/dL')",
                    [pid, f"enc_{i}"],
                )
        # Add 9 patients with condition '11111111' and 10 with '22222222' for exact 9/10 boundary.
        for i in range(10):
            pid = f"boundary_{i:028x}"
            con.execute(
                "INSERT INTO patients VALUES (?, DATE '1985-01-01', NULL, 'M', ?, ?)",
                [pid, f"bname_{i}", f"baddr_{i}"],
            )
            con.execute(
                "INSERT INTO conditions VALUES (?, ?, DATE '2021-01-01', NULL, '22222222', NULL)",
                [pid, f"benc_{i}"],
            )
            if i < 9:
                con.execute(
                    "INSERT INTO conditions VALUES (?, ?, DATE '2021-01-01', NULL, '11111111', NULL)",
                    [pid, f"benc_{i}"],
                )
    finally:
        con.close()


# -------------------- Unit tests: parsing & normalization --------------------


def test_parse_calendar_date_rules() -> None:
    assert parse_calendar_date("2020-05-01") == dt.date(2020, 5, 1)
    assert parse_calendar_date("2020/05/01") == dt.date(2020, 5, 1)
    assert parse_calendar_date("2024-02-29") == dt.date(2024, 2, 29)
    assert parse_calendar_date("2020-05-01T23:30:00-05:00") == dt.date(2020, 5, 1)
    assert parse_calendar_date("2020-05-01T00:15:30.987654+0530") == dt.date(2020, 5, 1)
    assert parse_calendar_date("2020-05-01T12:00") == dt.date(2020, 5, 1)
    assert parse_calendar_date("2020-05-01T12:00Z") == dt.date(2020, 5, 1)

    for bad in [
        "",
        "2023-02-29",
        "2023-13-01",
        "2023-04-31",
        "03/04/2020",
        "２０１７-01-01",
        "２０１７/01/01",
        "2020-05-01T25:00:00Z",
        "2020-05-01T12:60:00Z",
        "2020-05-01T12:00:60Z",
        "2020-05-01T12:00:00+25:00",
        "not-a-date",
    ]:
        assert parse_calendar_date(bad) is None, f"Should reject {bad!r}"


def test_normalize_drug_variants() -> None:
    for raw in [
        "Metformin hydrochloride",
        "500 MG Metformin Oral Tablet",
        "Glucophage",
        "Glucophage XR",
        "Riomet",
        "Fortamet",
        "Glumetza",
        "sitagliptin 50 MG / metformin 500 MG Oral Tablet",
        "Janumet",
    ]:
        assert normalize_drug(raw) == "metformin", f"Failed on {raw!r}"

    for negated in [
        "metforminoid",
        "non-metformin placebo",
        "non metformin therapy",
        "no metformin",
        "without metformin",
        "not metformin",
        "w/o metformin",
        "metformin-free",
        "Placebo (non-metformin)",
    ]:
        assert normalize_drug(negated) != "metformin", f"Should exclude {negated!r}"

    assert normalize_drug("Lipitor 20 MG Oral Tablet") == "atorvastatin"
    assert normalize_drug("Lantus 100 UNT/ML") == "insulin glargine"
    assert normalize_drug("CustomDrug 10 MG Oral Tablet") == "customdrug"


def test_convert_hba1c_to_percent() -> None:
    assert convert_hba1c_to_percent("5.8", "%") == pytest.approx(5.8)
    assert convert_hba1c_to_percent("5.8", " PERCENT ") == pytest.approx(5.8)
    assert convert_hba1c_to_percent("38.79", "mmol/mol") < 5.7
    assert convert_hba1c_to_percent("38.80", "mmol/mol") > 5.7
    assert convert_hba1c_to_percent("6.", "%") == pytest.approx(6.0)
    assert convert_hba1c_to_percent("6e0", "%") == pytest.approx(6.0)

    for val, unit in [
        ("6.0", "mg/dL"),
        ("6.0", "mmol/L"),
        ("6.0", ""),
        ("6.0", "null"),
        ("NaN", "%"),
        ("inf", "%"),
        ("-inf", "%"),
        ("1e309", "%"),
        ("0", "%"),
        ("-5.5", "%"),
        ("1_0", "%"),
        ("abc", "%"),
        ("<6.5", "%"),
    ]:
        assert convert_hba1c_to_percent(val, unit) is None, f"Should reject ({val!r}, {unit!r})"


# -------------------- Cross-check & break-it tests --------------------


def test_crosscheck_rich_fixture(tmp_path: pathlib.Path) -> None:
    data_dir = tmp_path / "raw"
    expected = _build_rich_fixture(data_dir)
    expected_ids = {f"p{i:02d}" for i in range(1, 13)} | {"x11b"}
    assert expected == len(expected_ids) == 13
    cohort = cohort_from_raw(data_dir)
    assert cohort == expected_ids
    assert count_from_raw(data_dir) == expected


def test_crosscheck_contract_regressions(tmp_path: pathlib.Path) -> None:
    """Verify Rules 1-6: conflicts, Unicode digits/spaces, code 860975 fallback,
    negated metformin, invalid optional STOP, and exact cohort_from_raw membership.
    """
    patients = [
        # conflict_inv: valid row + invalid-date sibling -> quarantined
        _patient("conflict_inv", "1980-01-01"),
        _patient("conflict_inv", "2023-02-29"),
        # conflict_miss: valid row + missing BIRTHDATE sibling -> quarantined
        _patient("conflict_miss", "1980-01-01"),
        _patient("conflict_miss", ""),
        # unicode_cancel: adult metformin + full-width underage date -> full-width rejected, KEPT!
        _patient("unicode_cancel", "2000-01-01"),
        # nbsp_id: NBSP-padded ID matches trimmed clinical rows -> KEPT!
        _patient("\u00a0nbsp_id\u00a0", "1980-01-01"),
        # code_blank_under18: blank desc + CODE 860975 at age 17 -> EXCLUDED!
        _patient("code_blank_under18", "2000-01-01"),
        # code_mismatch_under18: nonblank non-metformin desc + CODE 860975 at age 17 -> KEPT (uses desc)!
        _patient("code_mismatch_under18", "2000-01-01"),
        # negated_under18: negated metformin at age 17 + valid adult metformin -> KEPT!
        _patient("negated_under18", "2000-01-01"),
        # bad_stop_med_under18: valid START at age 17 + invalid STOP -> preserved, EXCLUDED!
        _patient("bad_stop_med_under18", "2000-01-01"),
        # bad_stop_cond_adult: diabetes with invalid optional STOP -> retained, KEPT!
        _patient("bad_stop_cond_adult", "1980-01-01"),
        # numeric_underscore: only HbA1c is 5_0 -> rejected, EXCLUDED!
        _patient("numeric_underscore", "1980-01-01"),
    ]
    conditions = [
        _cond("conflict_inv", "2020-01-01"),
        _cond("conflict_miss", "2020-01-01"),
        _cond("unicode_cancel", "2020-01-01"),
        _cond("nbsp_id", "2020-01-01"),
        _cond("code_blank_under18", "2020-01-01"),
        _cond("code_mismatch_under18", "2020-01-01"),
        _cond("negated_under18", "2020-01-01"),
        _cond("bad_stop_med_under18", "2020-01-01"),
        _cond("bad_stop_cond_adult", "2020-01-01", stop="2023-02-29"),
        _cond("numeric_underscore", "2020-01-01"),
    ]
    meds = [
        _med("conflict_inv", "2020-01-01", desc="metformin"),
        _med("conflict_miss", "2020-01-01", desc="metformin"),
        _med("unicode_cancel", "２０１７-01-01", desc="metformin"),
        _med("unicode_cancel", "2020-01-01", desc="metformin"),
        _med("nbsp_id", "2020-01-01", desc="metformin"),
        # Blank description with metformin RxNorm code 860975 at age 17
        _med("code_blank_under18", "2017-01-01", desc="", code="860975"),
        _med("code_blank_under18", "2020-01-01", desc="metformin", code="860975"),
        # Nonblank non-metformin description with code 860975 at age 17 (description wins!)
        _med("code_mismatch_under18", "2017-01-01", desc="lisinopril 10 MG", code="860975"),
        _med("code_mismatch_under18", "2020-01-01", desc="metformin", code="860975"),
        # Negated metformin descriptions at age 17
        _med("negated_under18", "2017-01-01", desc="non-metformin placebo", code="999999"),
        _med("negated_under18", "2017-02-01", desc="no metformin", code="999999"),
        _med("negated_under18", "2017-03-01", desc="without metformin", code="999999"),
        _med("negated_under18", "2020-01-01", desc="metformin", code="860975"),
        # Valid START at age 17 with invalid optional STOP
        _med("bad_stop_med_under18", "2017-01-01", desc="metformin", stop="2023-02-29"),
        _med("bad_stop_med_under18", "2020-01-01", desc="metformin"),
        _med("bad_stop_cond_adult", "2020-01-01", desc="metformin"),
        _med("numeric_underscore", "2020-01-01", desc="metformin"),
    ]
    obs = [
        _obs("conflict_inv", "2020-01-02", "6.5", "%"),
        _obs("conflict_miss", "2020-01-02", "6.5", "%"),
        _obs("unicode_cancel", "2020-01-02", "6.5", "%"),
        _obs("nbsp_id", "2020-01-02", "6.5", "%"),
        _obs("code_blank_under18", "2020-01-02", "6.5", "%"),
        _obs("code_mismatch_under18", "2020-01-02", "6.5", "%"),
        _obs("negated_under18", "2020-01-02", "6.5", "%"),
        _obs("bad_stop_med_under18", "2020-01-02", "6.5", "%"),
        _obs("bad_stop_cond_adult", "2020-01-02", "6.5", "%"),
        _obs("numeric_underscore", "2020-01-02", "5_0", "%"),
    ]
    data_dir = tmp_path / "regressions"
    _write_csv(data_dir / "patients.csv", PATIENT_HEADERS, patients)
    _write_csv(data_dir / "conditions.csv", CONDITION_HEADERS, conditions)
    _write_csv(data_dir / "medications.csv", MED_HEADERS, meds)
    _write_csv(data_dir / "observations.csv", OBS_HEADERS, obs)

    expected_ids = {
        "unicode_cancel",
        "nbsp_id",
        "code_mismatch_under18",
        "negated_under18",
        "bad_stop_cond_adult",
    }
    assert cohort_from_raw(data_dir) == expected_ids
    assert count_from_raw(data_dir) == len(expected_ids)


def test_crosscheck_subfolder_case_insensitive_old_synthea(tmp_path: pathlib.Path) -> None:
    nested = tmp_path / "parent" / "coherent-clinical-data-csv"
    _write_csv(
        nested / "patients.csv",
        [" id ", "BirthDate"],
        [{" id ": "p1", "BirthDate": "1970-01-01"}],
    )
    # Older Synthea variant: no SYSTEM or CATEGORY columns
    _write_csv(
        nested / "conditions.csv",
        ["start", "patient", "code"],
        [{"start": "2020-01-01", "patient": "p1", "code": "44054006"}],
    )
    _write_csv(
        nested / "medications.csv",
        ["start", "patient", "description"],
        [{"start": "2020-01-01", "patient": "p1", "description": "Glucophage"}],
    )
    _write_csv(
        nested / "observations.csv",
        ["date", "patient", "code", "value", "units"],
        [{"date": "2020-01-02", "patient": "p1", "code": "4548-4", "value": "6.5", "units": "%"}],
    )
    assert count_from_raw(tmp_path / "parent") == 1


def test_crosscheck_empty_and_missing_files(tmp_path: pathlib.Path) -> None:
    empty_dir = tmp_path / "empty"
    _write_csv(empty_dir / "patients.csv", PATIENT_HEADERS, [])
    _write_csv(empty_dir / "conditions.csv", CONDITION_HEADERS, [])
    _write_csv(empty_dir / "medications.csv", MED_HEADERS, [])
    _write_csv(empty_dir / "observations.csv", OBS_HEADERS, [])
    assert count_from_raw(empty_dir) == 0

    with pytest.raises(FileNotFoundError):
        count_from_raw(tmp_path / "nonexistent")

    bad_schema_dir = tmp_path / "bad_schema"
    _write_csv(bad_schema_dir / "patients.csv", ["WRONG_COL"], [{"WRONG_COL": "1"}])
    _write_csv(bad_schema_dir / "conditions.csv", CONDITION_HEADERS, [])
    _write_csv(bad_schema_dir / "medications.csv", MED_HEADERS, [])
    _write_csv(bad_schema_dir / "observations.csv", OBS_HEADERS, [])
    with pytest.raises(ValueError, match="patients.csv"):
        count_from_raw(bad_schema_dir)

    no_units_dir = tmp_path / "no_units"
    _write_csv(no_units_dir / "patients.csv", PATIENT_HEADERS, [_patient("p1", "1980-01-01")])
    _write_csv(no_units_dir / "conditions.csv", CONDITION_HEADERS, [_cond("p1", "2020-01-01")])
    _write_csv(no_units_dir / "medications.csv", MED_HEADERS, [_med("p1", "2020-01-01", desc="metformin")])
    _write_csv(
        no_units_dir / "observations.csv",
        ["DATE", "PATIENT", "CODE", "VALUE"],
        [{"DATE": "2020-01-02", "PATIENT": "p1", "CODE": "4548-4", "VALUE": "7.0"}],
    )
    assert count_from_raw(no_units_dir) == 0


# -------------------- FastAPI count API tests --------------------


def test_api_health_research_and_counts(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "clinical.duckdb"
    _build_clean_duckdb(db_path)
    app = api_module.create_app(db_path)
    client = TestClient(app)

    assert client.get("/health").json() == {"status": "ok"}

    # Research count is 12 (>= 10)
    r_res = client.get("/research")
    assert r_res.status_code == 200
    assert r_res.json() == {"count": 12}

    # These overlapping synthetic cohorts differ by fewer than ten.
    assert client.get("/counts?condition=44054006").status_code == 403
    assert client.get("/research").json() == {"count": 12}

    # Test each filter's standalone semantics with fresh release history.
    def standalone(*args, **kwargs):
        return TestClient(api_module.create_app(db_path)).get(*args, **kwargs)

    # Single filter >= 10
    r_cond = standalone("/counts", params={"condition": "44054006"})
    assert r_cond.status_code == 200
    assert r_cond.json() == {"count": 14}

    # Drug normalization in /counts
    r_drug = standalone("/counts", params={"drug": "Glucophage XR"})
    assert r_drug.status_code == 200
    assert r_drug.json() == {"count": 13}  # 12 adults + 1 underage

    # Multi-filter ANDed
    r_combo = standalone(
        "/counts",
        params={"condition": "44054006", "drug": "metformin", "lab": "4548-4", "op": "gt", "value": "5.7"},
    )
    assert r_combo.status_code == 200
    assert r_combo.json() == {"count": 12}

    # Lab presence without value/op
    r_lab_only = standalone("/counts", params={"lab": "4548-4"})
    assert r_lab_only.status_code == 200
    assert r_lab_only.json() == {"count": 15}

    # Verify gte/lt/lte/eq operators on HbA1c (values: 12 rows 5.8..6.9, 2 rows 5.5, 1 row 7.2)
    assert standalone("/counts", params={"lab": "4548-4", "op": "gte", "value": "5.8"}).json() == {"count": 13}
    assert standalone("/counts", params={"lab": "4548-4", "op": "lt", "value": "6.8"}).json() == {"count": 12}
    assert standalone("/counts", params={"lab": "4548-4", "op": "lte", "value": "6.5"}).json() == {"count": 10}
    assert standalone("/counts", params={"lab": "4548-4", "op": "eq", "value": "5.5"}).status_code == 403

    # Verify eq operator matches 10 equal values (200) and suppresses 1 unequal control (403)
    with duckdb.connect(str(db_path), read_only=False) as con_eq:
        for i in range(10):
            con_eq.execute(
                "INSERT INTO observations VALUES (?, ?, DATE '2021-01-01', '77777-1', '12.5', 'U/L')",
                [f"pseudo_{i:032x}", f"enc_eq_{i}"],
            )
        con_eq.execute(
            "INSERT INTO observations VALUES (?, 'enc_eq_ctrl', DATE '2021-01-01', '77777-1', '13.5', 'U/L')",
            [f"pseudo_{10:032x}"],
        )
    assert standalone("/counts", params={"lab": "77777-1", "op": "eq", "value": "12.5"}).json() == {"count": 10}
    assert standalone("/counts", params={"lab": "77777-1", "op": "eq", "value": "13.5"}).status_code == 403

    # Verify read-only per-request connection leaves no lock behind
    con_rw = duckdb.connect(str(db_path), read_only=False)
    try:
        assert con_rw.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 25
    finally:
        con_rw.close()

    # Exact suppression boundary: 9 -> 403, 10 -> 200
    r_9 = standalone("/counts", params={"condition": "11111111"})
    assert r_9.status_code == 403
    assert r_9.json() == {"detail": "Count suppressed for privacy"}

    r_10 = standalone("/counts", params={"condition": "22222222"})
    assert r_10.status_code == 200
    assert r_10.json() == {"count": 10}

    # Single-patient isolation attempt -> 403
    r_1 = standalone("/counts", params={"condition": "99999999"})
    assert r_1.status_code == 403
    assert r_1.json() == {"detail": "Count suppressed for privacy"}


def test_api_break_it_invalid_params_no_echo(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "clinical.duckdb"
    _build_clean_duckdb(db_path)
    app = api_module.create_app(db_path)
    client = TestClient(app)

    bad_urls = [
        "/counts",  # no filters
        "/counts?patient_id=SECRET_SENTINEL",  # unknown param
        "/counts?condition=44054006&ssn=SECRET_SENTINEL",  # unknown param with valid
        "/counts?condition=44054006&condition=SECRET_SENTINEL",  # duplicate key
        "/counts?value=SECRET_SENTINEL",  # value without lab
        "/counts?condition=44054006&value=5.7",  # value without lab
        "/counts?condition=44054006&op=gt",  # op without lab
        "/counts?lab=4548-4&op=gt",  # op without value
        "/counts?lab=4548-4&op=SECRET_SENTINEL&value=5.7",  # invalid op
        "/counts?lab=4548-4&op=gt&value=NaN",  # NaN
        "/counts?lab=4548-4&op=gt&value=inf",  # inf
        "/counts?lab=4548-4&op=gt&value=1_0",  # underscore
        "/counts?lab=4548-4&op=gt&value=SECRET_SENTINEL",  # nonnumeric
        "/counts?condition=",  # empty param
        "/research?extra=SECRET_SENTINEL",  # unexpected param on /research
    ]
    for url in bad_urls:
        resp = client.get(url)
        assert resp.status_code == 422, f"Expected 422 for {url}, got {resp.status_code}"
        body = resp.text
        assert "SECRET_SENTINEL" not in body, f"Echoed input for {url}: {body}"
        assert resp.json() == {"detail": "Invalid query parameters"}

    # SQL injection attempt is parameterized -> literal match count 0 -> 403 suppressed
    sqli = "44054006' OR '1'='1"
    resp_sqli = client.get("/counts", params={"condition": sqli})
    assert resp_sqli.status_code == 403
    assert resp_sqli.json() == {"detail": "Count suppressed for privacy"}
    assert sqli not in resp_sqli.text


def test_api_research_suppressed_and_missing_db_and_lazy_app(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing DB returns generic 503 without leaking path
    secret_path = tmp_path / "SECRET_PATH" / "missing.duckdb"
    client_missing = TestClient(api_module.create_app(secret_path))
    resp = client_missing.get("/research")
    assert resp.status_code == 503
    assert "SECRET_PATH" not in resp.text

    # Small DB (<10 matching) suppresses /research
    small_db = tmp_path / "small.duckdb"
    _build_clean_duckdb(small_db, total_patients=3)
    client_small = TestClient(api_module.create_app(small_db))
    r_small = client_small.get("/research")
    assert r_small.status_code == 403
    assert r_small.json() == {"detail": "Count suppressed for privacy"}

    # Module-level lazy app works when CLINICAL_DB is unset, then picks it up dynamically
    monkeypatch.delenv("CLINICAL_DB", raising=False)
    reloaded = importlib.reload(api_module)
    lazy_client = TestClient(reloaded.app)
    assert lazy_client.get("/health").status_code == 200
    assert lazy_client.get("/research").status_code == 503

    full_db = tmp_path / "full.duckdb"
    _build_clean_duckdb(full_db)
    monkeypatch.setenv("CLINICAL_DB", str(full_db))
    assert lazy_client.get("/research").json() == {"count": 12}


def test_api_drug_exact_match_and_aliases(tmp_path: pathlib.Path) -> None:
    """API matches exact stored drug name first (case-insensitive, whitespace-collapsed),
    preserving combination drugs, and falls back to clinical.pipeline.generic for aliases.
    """
    db_path = tmp_path / "drugs.duckdb"
    _build_clean_duckdb(db_path, total_patients=0)
    with duckdb.connect(str(db_path), read_only=False) as con:
        for i in range(15):
            pid = f"d_{i:032x}"
            con.execute(
                "INSERT INTO patients VALUES (?, DATE '1980-01-01', NULL, 'F', ?, ?)",
                [pid, f"n_{i}", f"a_{i}"],
            )
            con.execute(
                "INSERT INTO medications VALUES (?, 'e1', DATE '2021-01-01', NULL, '1', 'acetaminophen', 41)",
                [pid],
            )
            if i < 11:
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e2', DATE '2021-01-01', NULL, '2', 'acetaminophen / oxycodone', 41)",
                    [pid],
                )
            if i < 12:
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e3', DATE '2021-01-01', NULL, '3', 'donepezil / memantine', 41)",
                    [pid],
                )
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e4', DATE '2021-01-01', NULL, '4', 'lisinopril', 41)",
                    [pid],
                )
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e5', DATE '2021-01-01', NULL, '5', 'levothyroxine', 41)",
                    [pid],
                )
            if i < 10:
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e6', DATE '2021-01-01', NULL, '6', 'losartan potassium', 41)",
                    [pid],
                )
                con.execute(
                    "INSERT INTO medications VALUES (?, 'e7', DATE '2021-01-01', NULL, '7', 'metformin', 41)",
                    [pid],
                )

    def standalone(*args, **kwargs):
        return TestClient(api_module.create_app(db_path)).get(*args, **kwargs)

    # Exact match must NOT collapse combinations to the first ingredient.
    assert standalone("/counts", params={"drug": "acetaminophen"}).json() == {"count": 15}
    assert standalone("/counts", params={"drug": "acetaminophen / oxycodone"}).json() == {"count": 11}
    assert standalone("/counts", params={"drug": "  Acetaminophen   /   Oxycodone "}).json() == {"count": 11}
    assert standalone("/counts", params={"drug": "DONEPEZIL / MEMANTINE"}).json() == {"count": 12}
    # Stored salt form still matches exactly when present verbatim in DB.
    assert standalone("/counts", params={"drug": "losartan potassium"}).json() == {"count": 10}
    # Brand aliases fall back to clinical.pipeline.generic.
    assert standalone("/counts", params={"drug": "Glucophage"}).json() == {"count": 10}
    assert standalone("/counts", params={"drug": "Glucophage XR"}).json() == {"count": 10}
    assert standalone("/counts", params={"drug": "Zestril"}).json() == {"count": 12}
    assert standalone("/counts", params={"drug": "Synthroid"}).json() == {"count": 12}


def test_api_lab_unit_guards_and_numeric_regex(tmp_path: pathlib.Path) -> None:
    """API refuses threshold queries with HTTP 409 on mixed or noncanonical units,
    treats literal 'null' as missing, and rejects underscore numerics like '5_0'.
    """
    db_path = tmp_path / "units.duckdb"
    _build_clean_duckdb(db_path, total_patients=0)
    with duckdb.connect(str(db_path), read_only=False) as con:
        for i in range(10):
            pid = f"u_{i:032x}"
            con.execute(
                "INSERT INTO patients VALUES (?, DATE '1980-01-01', NULL, 'M', ?, ?)",
                [pid, f"n_{i}", f"a_{i}"],
            )
            # 29463-7 (weight): 9 kg + 1 g -> mixed units -> 409 on threshold
            con.execute(
                "INSERT INTO observations VALUES (?, 'e1', DATE '2021-01-01', '29463-7', ?, ?)",
                [pid, "90" if i < 9 else "60000", "kg" if i < 9 else "g"],
            )
            # 2339-0 (glucose): all mmol/L (noncanonical for known code) -> 409
            con.execute(
                "INSERT INTO observations VALUES (?, 'e2', DATE '2021-01-01', '2339-0', '5.5', 'mmol/L')",
                [pid],
            )
            # 8310-5 (temperature): all NULL unit (missing for known code) -> 409
            con.execute(
                "INSERT INTO observations VALUES (?, 'e3', DATE '2021-01-01', '8310-5', '37.0', NULL)",
                [pid],
            )
            # Unknown code 99990-1: mix of SQL NULL and literal 'null' -> same (missing), allowed
            con.execute(
                "INSERT INTO observations VALUES (?, 'e4', DATE '2021-01-01', '99990-1', '10', ?)",
                [pid, None if i < 5 else "null"],
            )
            # Unknown code 99990-2: mix of 'U/L' and literal 'null' -> mixed -> 409
            con.execute(
                "INSERT INTO observations VALUES (?, 'e5', DATE '2021-01-01', '99990-2', '10', ?)",
                [pid, "U/L" if i < 9 else "null"],
            )
            # Unknown code 99990-3: mix of 'U/L' and 'IU/L' -> mixed -> 409
            con.execute(
                "INSERT INTO observations VALUES (?, 'e6', DATE '2021-01-01', '99990-3', '10', ?)",
                [pid, "U/L" if i < 9 else "IU/L"],
            )
            # Unknown code 99990-4: 10 rows of '5_0' -> rejected by strict numeric regex
            con.execute(
                "INSERT INTO observations VALUES (?, 'e7', DATE '2021-01-01', '99990-4', '5_0', 'U/L')",
                [pid],
            )
        # Presence of 1 valid numeric row keeps count at 1 (<10 -> 403), not 10
        con.execute(
            "INSERT INTO observations VALUES (?, 'e8', DATE '2021-01-01', '99990-4', '6.0', 'U/L')",
            [f"u_{0:032x}"],
        )

    client = TestClient(api_module.create_app(db_path))

    for lab, val in [
        ("29463-7", "80"),
        ("2339-0", "5"),
        ("8310-5", "36"),
        ("99990-2", "5"),
        ("99990-3", "5"),
    ]:
        resp = client.get("/counts", params={"lab": lab, "op": "gt", "value": val})
        assert resp.status_code == 409, f"{lab} returned {resp.status_code}: {resp.text}"
        assert resp.json() == {"detail": "Incompatible or noncanonical lab units"}
        assert lab not in resp.text

    # Presence-only query without value still works even with mixed units.
    assert client.get("/counts", params={"lab": "29463-7"}).json() == {"count": 10}
    # SQL NULL and literal 'null' do not conflict on an unknown code.
    assert client.get("/counts", params={"lab": "99990-1", "op": "gt", "value": "5"}).json() == {"count": 10}
    # Underscore numerics are ignored by the strict numeric regex (count = 1 -> 403).
    assert client.get("/counts", params={"lab": "99990-4", "op": "gt", "value": "4"}).status_code == 403


# -------------------- Report tests --------------------


def test_write_report_normal_suppressed_and_privacy(tmp_path: pathlib.Path) -> None:
    audit = {
        "tables": {
            "patients": {"input": 100, "accepted": 95, "rejected": 5},
            "conditions": {"input": 0, "accepted": 0, "rejected": 0},
        },
        "rules": [
            {"table": "patients", "rule": "duplicate", "action": "removed", "rows": 2},
            {"table": "patients", "rule": "invalid_date", "action": "rejected", "rows": 3},
            {"table": "patients", "rule": "conflicting_patient_id", "action": "rejected", "rows": 0},
            {"table": "medications", "rule": "normalize_drug", "action": "transformed", "rows": 12},
        ],
        "unexpected_secret_key": "DO_NOT_LEAK_SSN",
    }
    research_ok = {"duckdb_count": 42, "pandas_count": 42, "match": True, "raw_ids": "DO_NOT_LEAK_ID"}

    out1 = tmp_path / "report_normal"
    ret = write_report(out1, audit, research_ok)
    assert ret is None
    text1 = (out1 / "data_quality.md").read_text(encoding="utf-8")
    assert "42" in text1
    assert "95.00%" in text1
    assert "N/A" in text1  # zero input rows handled safely
    assert "conflicting_patient_id" in text1
    assert "DO_NOT_LEAK_SSN" not in text1
    assert "DO_NOT_LEAK_ID" not in text1

    # Suppressed count even if caller forgot suppressed=True
    out2 = tmp_path / "report_suppressed"
    write_report(out2, audit, {"duckdb_count": 7, "pandas_count": 7, "match": True})
    text2 = (out2 / "data_quality.md").read_text(encoding="utf-8")
    assert "suppressed for privacy" in text2
    assert "| DuckDB Count | 7 |" not in text2


def test_write_report_top_reasons_and_recommendations(tmp_path: pathlib.Path) -> None:
    audit = {
        "tables": {
            "patients": {"input": 100, "accepted": 100, "rejected": 0},
            "observations": {"input": 1000, "accepted": 900, "rejected": 100},
        },
        "rules": [
            {"table": "patients", "rule": "duplicate", "action": "removed", "rows": 0},
            {"table": "observations", "rule": "duplicate", "action": "removed", "rows": 20},
            {"table": "observations", "rule": "non_numeric_observation", "action": "rejected", "rows": 75},
            {"table": "observations", "rule": "invalid_hba1c_unit", "action": "rejected", "rows": 5},
            {"table": "observations", "rule": "unit_normalized", "action": "transformed", "rows": 50},
        ],
    }
    research = {"duckdb_count": 20, "pandas_count": 20, "match": True, "suppressed": False}

    out = tmp_path / "report_recs"
    write_report(out, audit, research)
    text = (out / "data_quality.md").read_text(encoding="utf-8")

    assert "## Top Rejection Reasons and Recommendations by Table" in text
    assert "No rejection-driven remediation needed for `patients`" in text
    assert "1. `non_numeric_observation` (rejected): 75 rows (7.50% of input; 75.00% of table rejections)" in text
    assert "2. `duplicate` (removed): 20 rows (2.00% of input; 20.00% of table rejections)" in text
    assert "3. `invalid_hba1c_unit` (rejected): 5 rows (0.50% of input; 5.00% of table rejections)" in text
    assert "**Priority:** `observations` excludes 10.00%" in text
    assert "allowlisted categorical clinical observations" in text
    assert "UCUM units" in text
    # Transformed rules should not be ranked as rejection reasons.
    assert "1. `unit_normalized`" not in text
    assert "2. `unit_normalized`" not in text
    assert "3. `unit_normalized`" not in text


def _parse_research_cells(report_text: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for line in report_text.splitlines():
        if line.startswith("| DuckDB Count |"):
            cells["duckdb"] = line.split("|")[2].strip()
        elif line.startswith("| Pandas Cross-Check Count |"):
            cells["pandas"] = line.split("|")[2].strip()
    return cells


def test_write_report_overlapping_transforms_and_asymmetric_suppression(
    tmp_path: pathlib.Path,
) -> None:
    audit = {
        "tables": {
            "patients": {"input": 1, "accepted": 1, "rejected": 0},
        },
        "rules": [
            {"table": "patients", "rule": "whitespace_trimmed", "action": "transformed", "rows": 1},
            {"table": "patients", "rule": "patient_pseudonymized", "action": "transformed", "rows": 1},
        ],
    }
    out_overlap = tmp_path / "report_overlap"
    write_report(out_overlap, audit, {"duckdb_count": 12, "pandas_count": 12, "match": True})
    text = (out_overlap / "data_quality.md").read_text(encoding="utf-8")
    assert "| Action | Total Rule Applications |" in text
    assert "| Total Rows Affected |" not in text
    assert "| transformed | 2 |" in text
    assert "overlap" in text.lower()
    assert _parse_research_cells(text) == {"duckdb": "12", "pandas": "12"}

    # Asymmetric small and missing counts must suppress BOTH research cells.
    for idx, res in enumerate(
        [
            {"duckdb_count": 12, "pandas_count": 7, "match": False},
            {"duckdb_count": 7, "pandas_count": 12, "match": False},
            {"duckdb_count": None, "pandas_count": 12, "match": False},
            {"duckdb_count": 12, "pandas_count": None, "match": False},
        ]
    ):
        out_asym = tmp_path / f"report_asym_{idx}"
        write_report(out_asym, audit, res)
        asym_text = (out_asym / "data_quality.md").read_text(encoding="utf-8")
        assert _parse_research_cells(asym_text) == {
            "duckdb": "suppressed for privacy",
            "pandas": "suppressed for privacy",
        }
        assert "| 12 |" not in asym_text
        assert "| 7 |" not in asym_text


# -------------------- Lazy integration test (runs once core pipeline is merged) --------------------


@pytest.mark.skipif(
    importlib.util.find_spec("clinical.pipeline") is None,
    reason="Core DuckDB pipeline not present in standalone agy-work directory",
)
def test_integration_with_core_pipeline_and_date_shift(tmp_path: pathlib.Path) -> None:
    data_dir = tmp_path / "raw"
    expected = _build_rich_fixture(data_dir)
    salt = "synthetic-test-salt-not-a-secret"

    out_plain = tmp_path / "out_plain"
    res_plain = subprocess.run(
        [sys.executable, "-m", "clinical", "run", "--data", str(data_dir), "--out", str(out_plain), "--salt", salt],
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_plain.returncode == 0
    research_plain = json.loads((out_plain / "research.json").read_text(encoding="utf-8"))
    assert research_plain["match"] is True
    assert research_plain["duckdb_count"] == expected
    assert research_plain["pandas_count"] == count_from_raw(data_dir)
    assert cohort_from_raw(data_dir) == {f"p{i:02d}" for i in range(1, 13)} | {"x11b"}

    client = TestClient(api_module.create_app(out_plain / "clinical.duckdb"))
    assert client.get("/research").json() == {"count": expected}

    out_shift = tmp_path / "out_shift"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "clinical",
            "run",
            "--data",
            str(data_dir),
            "--out",
            str(out_shift),
            "--salt",
            salt,
            "--shift-dates",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    research_shift = json.loads((out_shift / "research.json").read_text(encoding="utf-8"))
    assert research_shift["match"] is True
    assert research_shift["duckdb_count"] == expected

    report_text = (out_plain / "data_quality.md").read_text(encoding="utf-8")
    assert "SynthFirst_p01" not in report_text
    assert "000-00-0p01" not in report_text
