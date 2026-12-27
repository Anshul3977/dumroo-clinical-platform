"""End-to-end adversarial ("break it") tests for the full CLI and FastAPI app.

Uses generated synthetic fixtures and runtime-generated salts only. No real
patient data or persisted secrets are used.
"""

from __future__ import annotations

import csv
import datetime as dt
import importlib.util
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys

import duckdb
import pytest
from fastapi.testclient import TestClient

from clinical.api import create_app

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("clinical.pipeline") is None,
    reason="Core DuckDB pipeline is required for end-to-end CLI tests",
)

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


def _make_qualifying_cohort(
    count: int,
    *,
    prefix: str = "cohort",
    include_optional_dates: bool = False,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """Create `count` distinct adult diabetic patients on metformin with HbA1c > 5.7%."""
    patients: list[dict[str, str]] = []
    conditions: list[dict[str, str]] = []
    medications: list[dict[str, str]] = []
    observations: list[dict[str, str]] = []

    for idx in range(1, count + 1):
        pid = f"{prefix}-p{idx:02d}"
        birth = dt.date(1975 + (idx % 20), 1 + (idx % 12), 1 + (idx % 25))
        death = (dt.date(2025, 6, 1) + dt.timedelta(days=idx)).isoformat() if include_optional_dates and idx % 3 == 0 else ""
        cond_start = dt.date(2020, 1, 10) + dt.timedelta(days=idx)
        cond_stop = (cond_start + dt.timedelta(days=180)).isoformat() if include_optional_dates and idx % 2 == 0 else ""
        med_start = dt.date(2021, 2, 1) + dt.timedelta(days=idx)
        med_stop = (med_start + dt.timedelta(days=90)).isoformat() if include_optional_dates and idx % 2 == 1 else ""
        obs_date = med_start + dt.timedelta(days=15 + (idx % 10))

        patients.append(
            {
                "Id": pid,
                "BIRTHDATE": birth.isoformat(),
                "DEATHDATE": death,
                "SSN": f"900-00-{idx:04d}",
                "DRIVERS": f"DRV-{prefix}-{idx:04d}",
                "PASSPORT": f"PAS-{prefix}-{idx:04d}",
                "FIRST": f"First{prefix}{idx:02d}",
                "LAST": f"Last{prefix}{idx:02d}",
                "GENDER": "F" if idx % 2 == 0 else "M",
                "ADDRESS": f"{100 + idx} Test Ave",
                "CITY": "Testville",
                "STATE": "MA",
                "ZIP": f"021{idx:02d}",
            }
        )
        conditions.append(
            {
                "START": cond_start.isoformat(),
                "STOP": cond_stop,
                "PATIENT": pid,
                "ENCOUNTER": f"enc-c-{prefix}-{idx:02d}",
                "SYSTEM": "http://snomed.info/sct",
                "CODE": "44054006",
                "DESCRIPTION": "Diabetes",
            }
        )
        medications.append(
            {
                "START": f"{med_start.isoformat()}T09:30:00Z",
                "STOP": f"{med_stop}T10:00:00Z" if med_stop else "",
                "PATIENT": pid,
                "PAYER": f"payer-{prefix}-{idx:02d}",
                "ENCOUNTER": f"enc-m-{prefix}-{idx:02d}",
                "CODE": "860975",
                "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
            }
        )
        observations.append(
            {
                "DATE": f"{obs_date.isoformat()}T11:15:00Z",
                "PATIENT": pid,
                "ENCOUNTER": f"enc-o-{prefix}-{idx:02d}",
                "CATEGORY": "laboratory",
                "CODE": "4548-4",
                "DESCRIPTION": "Hemoglobin A1c",
                "VALUE": f"{6.0 + (idx % 5) * 0.3:.1f}",
                "UNITS": "%",
            }
        )

    return patients, conditions, medications, observations


def _write_dataset(
    data_dir: pathlib.Path,
    patients: list[dict[str, str]],
    conditions: list[dict[str, str]],
    medications: list[dict[str, str]],
    observations: list[dict[str, str]],
) -> None:
    _write_csv(data_dir / "patients.csv", PATIENT_HEADERS, patients)
    _write_csv(data_dir / "conditions.csv", CONDITION_HEADERS, conditions)
    _write_csv(data_dir / "medications.csv", MED_HEADERS, medications)
    _write_csv(data_dir / "observations.csv", OBS_HEADERS, observations)


def _run_cli(
    data_dir: pathlib.Path,
    out_dir: pathlib.Path,
    salt: str,
    *,
    shift_dates: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env["CLINICAL_SALT"] = salt
    cmd = [
        sys.executable,
        "-m",
        "clinical",
        "run",
        "--data",
        str(data_dir),
        "--out",
        str(out_dir),
    ]
    if shift_dates:
        cmd.append("--shift-dates")
    return subprocess.run(cmd, capture_output=True, env=env, check=False)


def test_hba1c_wrong_unit_rejected_end_to_end(tmp_path: pathlib.Path) -> None:
    patients, conditions, medications, observations = _make_qualifying_cohort(10, prefix="u")

    # Add an 11th diabetic adult on metformin whose only HbA1c rows have invalid/blank units.
    bad_pid = "wrong-unit-patient"
    patients.append({"Id": bad_pid, "BIRTHDATE": "1982-04-12", "GENDER": "M"})
    conditions.append(
        {"START": "2020-01-01", "PATIENT": bad_pid, "ENCOUNTER": "enc-u-c", "CODE": "44054006"}
    )
    medications.append(
        {
            "START": "2021-01-01",
            "PATIENT": bad_pid,
            "ENCOUNTER": "enc-u-m",
            "CODE": "860975",
            "DESCRIPTION": "Glucophage XR",
        }
    )
    observations.extend(
        [
            {
                "DATE": "2021-02-01",
                "PATIENT": bad_pid,
                "ENCOUNTER": "enc-u-o1",
                "CODE": "4548-4",
                "VALUE": "8.4",
                "UNITS": "mg/dL",
            },
            {
                "DATE": "2021-02-02",
                "PATIENT": bad_pid,
                "ENCOUNTER": "enc-u-o2",
                "CODE": "4548-4",
                "VALUE": "7.9",
                "UNITS": "g/dL",
            },
            {
                "DATE": "2021-02-03",
                "PATIENT": bad_pid,
                "ENCOUNTER": "enc-u-o3",
                "CODE": "4548-4",
                "VALUE": "9.1",
                "UNITS": "",
            },
        ]
    )

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc = _run_cli(data_dir, out_dir, secrets.token_hex(32))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    research = json.loads((out_dir / "research.json").read_text(encoding="utf-8"))
    assert research == {"duckdb_count": None, "pandas_count": None, "match": True, "suppressed": True}
    _check_private_count(out_dir, 10)

    audit = json.loads((out_dir / "audit.json").read_text(encoding="utf-8"))
    invalid_unit_rules = [
        r for r in audit["rules"] if r["table"] == "observations" and r["rule"] == "invalid_hba1c_unit"
    ]
    assert len(invalid_unit_rules) == 1
    assert invalid_unit_rules[0]["rows"] == 3

    with (out_dir / "rejected.csv").open(encoding="utf-8") as f:
        rejected_rows = list(csv.DictReader(f))
    assert [r["reason"] for r in rejected_rows if r["source_table"] == "observations"] == [
        "invalid_hba1c_unit",
        "invalid_hba1c_unit",
        "invalid_hba1c_unit",
    ]
    assert bad_pid not in (out_dir / "rejected.csv").read_text(encoding="utf-8")

    client = TestClient(create_app(out_dir / "clinical.duckdb"))
    assert client.get("/research").status_code == 403
    assert client.get("/counts?lab=4548-4&op=gt&value=5.7").status_code == 403


def test_impossible_date_2023_02_29_rejected_end_to_end(tmp_path: pathlib.Path) -> None:
    patients, conditions, medications, observations = _make_qualifying_cohort(10, prefix="d")

    # Patients with impossible birthdate and impossible deathdate.
    patients.append({"Id": "bad-dob", "BIRTHDATE": "2023-02-29", "GENDER": "F"})
    patients.append({"Id": "bad-dod", "BIRTHDATE": "1985-03-01", "DEATHDATE": "2023-02-29", "GENDER": "M"})

    # Three otherwise valid diabetic adults whose qualifying clinical dates are 2023-02-29.
    for suffix in ("cond", "med", "obs"):
        pid = f"bad-date-{suffix}"
        patients.append({"Id": pid, "BIRTHDATE": "1980-05-05", "GENDER": "F"})
        conditions.append(
            {
                "START": "2023-02-29" if suffix == "cond" else "2020-01-01",
                "STOP": "",
                "PATIENT": pid,
                "ENCOUNTER": f"enc-bd-{suffix}-c",
                "CODE": "44054006",
            }
        )
        medications.append(
            {
                "START": "2023-02-29" if suffix == "med" else "2021-01-01",
                "STOP": "",
                "PATIENT": pid,
                "ENCOUNTER": f"enc-bd-{suffix}-m",
                "CODE": "860975",
                "DESCRIPTION": "Metformin hydrochloride",
            }
        )
        observations.append(
            {
                "DATE": "2023-02-29" if suffix == "obs" else "2022-01-01",
                "PATIENT": pid,
                "ENCOUNTER": f"enc-bd-{suffix}-o",
                "CODE": "4548-4",
                "VALUE": "8.0",
                "UNITS": "%",
            }
        )

    # Also test invalid optional STOP dates on valid patients (retained with STOP = NULL).
    conditions.append(
        {"START": "2020-02-01", "STOP": "2023-02-29", "PATIENT": "d-p01", "CODE": "44054006"}
    )
    medications.append(
        {
            "START": "2021-03-01",
            "STOP": "2023-02-29",
            "PATIENT": "d-p01",
            "DESCRIPTION": "lisinopril 10 MG Oral Tablet",
        }
    )

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc = _run_cli(data_dir, out_dir, secrets.token_hex(32))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    research = json.loads((out_dir / "research.json").read_text(encoding="utf-8"))
    assert research == {"duckdb_count": None, "pandas_count": None, "match": True, "suppressed": True}
    _check_private_count(out_dir, 10)

    audit = json.loads((out_dir / "audit.json").read_text(encoding="utf-8"))
    invalid_by_table = {
        r["table"]: r["rows"] for r in audit["rules"] if r["rule"] == "invalid_date"
    }
    assert invalid_by_table == {
        "patients": 2,
        "conditions": 1,
        "medications": 1,
        "observations": 1,
    }
    cleared_by_table = {
        r["table"]: r["rows"] for r in audit["rules"] if r["rule"] == "invalid_stop_cleared"
    }
    assert cleared_by_table == {"conditions": 1, "medications": 1}
    assert "2023-02-29" not in (out_dir / "rejected.csv").read_text(encoding="utf-8")

    with duckdb.connect(str(out_dir / "clinical.duckdb"), read_only=True) as con:
        assert con.execute(
            "SELECT stop FROM conditions WHERE start = DATE '2020-02-01'"
        ).fetchall() == [(None,)]
        assert con.execute(
            "SELECT stop FROM medications WHERE drug = 'lisinopril'"
        ).fetchall() == [(None,)]

    client = TestClient(create_app(out_dir / "clinical.duckdb"))
    assert client.get("/research").status_code == 403


def test_unknown_patient_rejected_end_to_end(tmp_path: pathlib.Path) -> None:
    patients, conditions, medications, observations = _make_qualifying_cohort(10, prefix="k")

    # Conflicting patient ID causes both patient rows to be rejected, turning its clinical rows unknown.
    patients.append({"Id": "conflict-id", "BIRTHDATE": "1981-01-01", "GENDER": "F"})
    patients.append({"Id": "conflict-id", "BIRTHDATE": "1982-01-01", "GENDER": "F"})

    for pid in ("ghost-patient-01", "conflict-id"):
        conditions.append({"START": "2020-01-01", "PATIENT": pid, "CODE": "44054006"})
        medications.append(
            {"START": "2021-01-01", "PATIENT": pid, "DESCRIPTION": "Metformin hydrochloride"}
        )
        observations.append(
            {"DATE": "2021-02-01", "PATIENT": pid, "CODE": "4548-4", "VALUE": "9.0", "UNITS": "%"}
        )

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc = _run_cli(data_dir, out_dir, secrets.token_hex(32))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    research = json.loads((out_dir / "research.json").read_text(encoding="utf-8"))
    assert research == {"duckdb_count": 10, "pandas_count": 10, "match": True, "suppressed": False}

    audit = json.loads((out_dir / "audit.json").read_text(encoding="utf-8"))
    conflict_rows = [
        r["rows"]
        for r in audit["rules"]
        if r["table"] == "patients" and r["rule"] == "conflicting_patient_id"
    ]
    assert conflict_rows == [2]

    unknown_by_table = {
        r["table"]: r["rows"] for r in audit["rules"] if r["rule"] == "unknown_patient"
    }
    assert unknown_by_table == {"conditions": 2, "medications": 2, "observations": 2}

    client = TestClient(create_app(out_dir / "clinical.duckdb"))
    assert client.get("/research").json() == {"count": 10}


def test_single_patient_query_refused_by_api(tmp_path: pathlib.Path) -> None:
    patients, conditions, medications, observations = _make_qualifying_cohort(12, prefix="s")

    # Make patient s-p12 uniquely identifiable by a rare condition, drug, lab code, and high HbA1c.
    target = "s-p12"
    conditions.append({"START": "2021-05-01", "PATIENT": target, "CODE": "99999901"})
    medications.append({"START": "2021-06-01", "PATIENT": target, "DESCRIPTION": "rareagent"})
    observations.append(
        {"DATE": "2021-07-01", "PATIENT": target, "CODE": "99999-1", "VALUE": "42", "UNITS": "U/L"}
    )
    observations.append(
        {"DATE": "2021-07-02", "PATIENT": target, "CODE": "4548-4", "VALUE": "12.4", "UNITS": "%"}
    )

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc = _run_cli(data_dir, out_dir, secrets.token_hex(32))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    # Independently confirm each intended singleton matches exactly 1 patient and absent matches 0.
    with duckdb.connect(str(out_dir / "clinical.duckdb"), read_only=True) as con:
        assert con.execute("SELECT COUNT(DISTINCT patient_id) FROM conditions WHERE code = '99999901'").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(DISTINCT patient_id) FROM medications WHERE LOWER(drug) = 'rareagent'").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(DISTINCT patient_id) FROM observations WHERE code = '99999-1' AND TRY_CAST(value AS DOUBLE) = 42").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(DISTINCT patient_id) FROM observations WHERE code = '4548-4' AND TRY_CAST(value AS DOUBLE) > 12.0").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(DISTINCT patient_id) FROM conditions WHERE code = '00000000'").fetchone()[0] == 0

    client = TestClient(create_app(out_dir / "clinical.duckdb"))
    assert client.get("/research").status_code == 200
    assert client.get("/research").json() == {"count": 12}
    assert client.get("/counts?condition=44054006").json() == {"count": 12}

    # Every query isolating the single patient (or 0 patients) must be refused with HTTP 403.
    suppressed_queries = [
        "/counts?condition=99999901",
        "/counts?drug=rareagent",
        "/counts?lab=99999-1&op=eq&value=42",
        "/counts?lab=4548-4&op=gt&value=12.0",
        "/counts?condition=44054006&drug=rareagent",
        "/counts?condition=00000000",
    ]
    for query in suppressed_queries:
        resp = client.get(query)
        assert resp.status_code == 403, f"{query} returned {resp.status_code}: {resp.text}"
        assert resp.json() == {"detail": "Count suppressed for privacy"}

    # Direct patient lookup parameter must be rejected without echoing user input.
    direct = client.get("/counts?patient_id=s-p12")
    assert direct.status_code == 422
    assert "patient_id" not in direct.text
    assert "s-p12" not in direct.text


def test_comprehensive_privacy_no_identifier_or_salt_leak(tmp_path: pathlib.Path) -> None:
    salt = secrets.token_hex(32)
    secrets_to_check: list[str] = [salt, salt.upper(), salt.lower()]
    zipcodes_to_check: list[str] = []

    patients: list[dict[str, str]] = []
    conditions: list[dict[str, str]] = []
    medications: list[dict[str, str]] = []
    observations: list[dict[str, str]] = []

    for idx in range(1, 13):
        tag = f"ZXQ{idx:02d}"
        pid = f"PID-{tag}-SYNTH"
        pfx = f"PFX{tag}"
        first = f"FIRSTNAME{tag}"
        last = f"LASTNAME{tag}"
        sfx = f"SFX{tag}"
        maiden = f"MAIDEN{tag}"
        ssn = f"999-{idx:02d}-{4000 + idx}"
        drivers = f"DRV{tag}7788"
        passport = f"PASP{tag}9911"
        addr = f"{700 + idx} PRIVACYWAY {tag}"
        city = f"CITY{tag}"
        zipcode = f"99{idx:03d}"
        birthplace = f"BPLACE{tag}"
        enc_c = f"ENCCOND{tag}"
        enc_m = f"ENCMED{tag}"
        enc_o = f"ENCOBS{tag}"
        payer = f"PAYER{tag}"
        cond_desc = f"CONDDESC{tag}"

        zipcodes_to_check.append(zipcode)
        secrets_to_check.extend(
            [
                pid,
                pfx,
                first,
                last,
                sfx,
                maiden,
                ssn,
                drivers,
                passport,
                addr,
                city,
                birthplace,
                enc_c,
                enc_m,
                enc_o,
                payer,
                cond_desc,
            ]
        )

        patients.append(
            {
                "Id": pid,
                "BIRTHDATE": dt.date(1970 + idx, 3, 10).isoformat(),
                "DEATHDATE": dt.date(2025, 4, idx).isoformat() if idx % 4 == 0 else "",
                "SSN": ssn,
                "DRIVERS": drivers,
                "PASSPORT": passport,
                "PREFIX": pfx,
                "FIRST": first,
                "LAST": last,
                "SUFFIX": sfx,
                "MAIDEN": maiden,
                "MARITAL": "M",
                "RACE": "white",
                "ETHNICITY": "nonhispanic",
                "GENDER": "F" if idx % 2 == 0 else "M",
                "BIRTHPLACE": birthplace,
                "ADDRESS": addr,
                "CITY": city,
                "STATE": "MA",
                "COUNTY": "Suffolk",
                "FIPS": "25025",
                "ZIP": zipcode,
                "LAT": "42.3601",
                "LON": "-71.0589",
                "HEALTHCARE_EXPENSES": "1234.56",
                "HEALTHCARE_COVERAGE": "567.89",
                "INCOME": "77777",
            }
        )
        conditions.append(
            {
                "START": "2020-01-15",
                "STOP": "",
                "PATIENT": pid,
                "ENCOUNTER": enc_c,
                "SYSTEM": "http://snomed.info/sct",
                "CODE": "44054006",
                "DESCRIPTION": cond_desc,
            }
        )
        medications.append(
            {
                "START": "2021-01-15T08:00:00Z",
                "STOP": "",
                "PATIENT": pid,
                "PAYER": payer,
                "ENCOUNTER": enc_m,
                "CODE": "860975",
                "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
            }
        )
        observations.append(
            {
                "DATE": "2021-02-20T09:00:00Z",
                "PATIENT": pid,
                "ENCOUNTER": enc_o,
                "CATEGORY": "laboratory",
                "CODE": "4548-4",
                "DESCRIPTION": "Hemoglobin A1c",
                "VALUE": "6.8",
                "UNITS": "%",
            }
        )

    # Include an unknown patient row with distinctive tokens to verify rejected.csv stays clean.
    ghost_pid = "PID-ZXQGHOST-99"
    ghost_enc = "ENC-ZXQGHOST-99"
    secrets_to_check.extend([ghost_pid, ghost_enc])
    conditions.append(
        {
            "START": "2022-01-01",
            "PATIENT": ghost_pid,
            "ENCOUNTER": ghost_enc,
            "CODE": "44054006",
            "DESCRIPTION": "GHOSTDESCZXQ",
        }
    )
    secrets_to_check.append("GHOSTDESCZXQ")

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc = _run_cli(data_dir, out_dir, salt, shift_dates=True)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    expected_files = {
        "clinical.duckdb",
        "patients.csv",
        "conditions.csv",
        "medications.csv",
        "observations.csv",
        "rejected.csv",
        "audit.json",
        "research.json",
        "data_quality.md",
    }
    actual_files = {p.name for p in out_dir.iterdir()}
    assert expected_files.issubset(actual_files)
    assert not any(name.endswith((".wal", ".tmp")) for name in actual_files)

    # Scan CLI stdout/stderr for every original identifier, ZIP code, and the salt.
    for stream_name, raw_bytes in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        for token in (*secrets_to_check, *zipcodes_to_check):
            assert token.encode("utf-8") not in raw_bytes, f"Leaked {token!r} in CLI {stream_name}"

    # Scan every output file (including binary clinical.duckdb) for every identifier and the salt.
    # For short 5-digit numeric ZIP codes, mask exact 32-char lowercase hex pseudonyms so random
    # digest substrings (e.g. '99001' inside an HMAC-SHA256 hex ID) cannot cause false positives.
    hex_digest_re = re.compile(rb"(?<![0-9a-fA-F])[0-9a-f]{32}(?![0-9a-fA-F])")
    for out_file in sorted(out_dir.rglob("*")):
        if not out_file.is_file():
            continue
        blob = out_file.read_bytes()
        for token in secrets_to_check:
            assert token.encode("utf-8") not in blob, f"Leaked {token!r} in {out_file.name}"
        masked = hex_digest_re.sub(b" ", blob)
        for zipcode in zipcodes_to_check:
            assert zipcode.encode("utf-8") not in masked, f"Leaked {zipcode!r} in {out_file.name}"

    # Also verify DuckDB catalog schema (exact tables & lowercase columns) and decoded cell values.
    expected_schema = {
        "patients": ["patient_id", "birthdate", "deathdate", "gender", "name_pseudonym", "address_pseudonym"],
        "conditions": ["patient_id", "encounter_id", "start", "stop", "code", "description"],
        "medications": ["patient_id", "encounter_id", "start", "stop", "code", "drug", "age_at_start"],
        "observations": ["patient_id", "encounter_id", "date", "code", "value", "units"],
        "rejected": ["source_table", "row_number", "reason"],
        "audit": ["table", "rule", "action", "rows"],
        "dashboard_build": ["build_id"],
    }
    hex32_re = re.compile(r"^[0-9a-f]{32}$")
    with duckdb.connect(str(out_dir / "clinical.duckdb"), read_only=True) as con:
        actual_tables = {
            r[0] for r in con.execute("SHOW TABLES").fetchall()
        }
        assert actual_tables == set(expected_schema.keys())
        for table, expected_cols in expected_schema.items():
            actual_cols = [r[0] for r in con.execute(f'DESCRIBE "{table}"').fetchall()]
            assert actual_cols == expected_cols, f"Schema mismatch on {table}: {actual_cols}"
            for row in con.execute(f'SELECT * FROM "{table}"').fetchall():
                for col_name, val in zip(expected_cols, row, strict=True):
                    if val is None:
                        continue
                    text = str(val)
                    if col_name in {"patient_id", "encounter_id", "name_pseudonym", "address_pseudonym"}:
                        assert hex32_re.match(text), f"Non-digest pseudonym in {table}.{col_name}: {text!r}"
                    else:
                        for zipcode in zipcodes_to_check:
                            assert zipcode not in text, f"Leaked ZIP {zipcode!r} in {table}.{col_name}"
                    for token in secrets_to_check:
                        assert token not in text, f"Leaked {token!r} in {table}.{col_name}"

    research = json.loads((out_dir / "research.json").read_text(encoding="utf-8"))
    assert research == {"duckdb_count": 12, "pandas_count": 12, "match": True, "suppressed": False}

    client = TestClient(create_app(out_dir / "clinical.duckdb"))
    resp = client.get("/research")
    assert resp.status_code == 200
    assert resp.json() == {"count": 12}


def test_date_shifting_end_to_end_across_all_four_files(tmp_path: pathlib.Path) -> None:
    salt = secrets.token_hex(32)
    patients, conditions, medications, observations = _make_qualifying_cohort(
        12, prefix="sh", include_optional_dates=True
    )

    # Add two non-qualifying boundary patients: age 17 at first metformin, and same-day HbA1c.
    patients.extend(
        [
            {"Id": "sh-under18", "BIRTHDATE": "2004-06-02", "GENDER": "F"},
            {"Id": "sh-sameday", "BIRTHDATE": "1980-06-02", "GENDER": "M"},
        ]
    )
    conditions.extend(
        [
            {"START": "2020-01-01", "PATIENT": "sh-under18", "ENCOUNTER": "enc-u18-c", "CODE": "44054006"},
            {"START": "2020-01-01", "PATIENT": "sh-sameday", "ENCOUNTER": "enc-sd-c", "CODE": "44054006"},
        ]
    )
    medications.extend(
        [
            {
                "START": "2022-06-01",
                "PATIENT": "sh-under18",
                "ENCOUNTER": "enc-u18-m",
                "DESCRIPTION": "Metformin hydrochloride",
            },
            {
                "START": "2022-06-01",
                "PATIENT": "sh-sameday",
                "ENCOUNTER": "enc-sd-m",
                "DESCRIPTION": "Metformin hydrochloride",
            },
        ]
    )
    observations.extend(
        [
            {
                "DATE": "2023-01-01",
                "PATIENT": "sh-under18",
                "ENCOUNTER": "enc-u18-o",
                "CODE": "4548-4",
                "VALUE": "8.0",
                "UNITS": "%",
            },
            {
                "DATE": "2022-06-01",
                "PATIENT": "sh-sameday",
                "ENCOUNTER": "enc-sd-o",
                "CODE": "4548-4",
                "VALUE": "8.0",
                "UNITS": "%",
            },
        ]
    )

    data_dir = tmp_path / "data"
    out_plain = tmp_path / "out_plain"
    out_shift = tmp_path / "out_shift"
    _write_dataset(data_dir, patients, conditions, medications, observations)

    proc_plain = _run_cli(data_dir, out_plain, salt, shift_dates=False)
    proc_shift = _run_cli(data_dir, out_shift, salt, shift_dates=True)
    assert proc_plain.returncode == 0, proc_plain.stderr.decode("utf-8", errors="replace")
    assert proc_shift.returncode == 0, proc_shift.stderr.decode("utf-8", errors="replace")

    res_plain = json.loads((out_plain / "research.json").read_text(encoding="utf-8"))
    res_shift = json.loads((out_shift / "research.json").read_text(encoding="utf-8"))
    assert res_plain == {"duckdb_count": None, "pandas_count": None, "match": True, "suppressed": True}
    assert res_shift == res_plain
    _check_private_count(out_plain, 12)
    _check_private_count(out_shift, 12)

    assert TestClient(create_app(out_plain / "clinical.duckdb")).get("/research").status_code == 403
    assert TestClient(create_app(out_shift / "clinical.duckdb")).get("/research").status_code == 403

    audit_plain = json.loads((out_plain / "audit.json").read_text(encoding="utf-8"))
    audit_shift = json.loads((out_shift / "audit.json").read_text(encoding="utf-8"))
    assert all(r["rows"] == 0 for r in audit_plain["rules"] if r["rule"] == "date_shifted")
    shifted_counts = {r["table"]: r["rows"] for r in audit_shift["rules"] if r["rule"] == "date_shifted"}
    assert shifted_counts == {
        "patients": 14,
        "conditions": 14,
        "medications": 14,
        "observations": 14,
    }

    with (
        duckdb.connect(str(out_plain / "clinical.duckdb"), read_only=True) as db_plain,
        duckdb.connect(str(out_shift / "clinical.duckdb"), read_only=True) as db_shift,
    ):
        plain_patients = db_plain.execute(
            "SELECT patient_id, birthdate, deathdate FROM patients ORDER BY patient_id"
        ).fetchall()
        shift_patients = db_shift.execute(
            "SELECT patient_id, birthdate, deathdate FROM patients ORDER BY patient_id"
        ).fetchall()
        assert len(plain_patients) == len(shift_patients) == 14

        offsets: dict[str, int] = {}
        for (pid1, dob1, dod1), (pid2, dob2, dod2) in zip(
            plain_patients, shift_patients, strict=True
        ):
            assert pid1 == pid2
            offset = (dob2 - dob1).days
            assert offset != 0
            assert abs(offset) <= 365
            offsets[pid1] = offset
            if dod1 is not None:
                assert (dod2 - dod1).days == offset
            else:
                assert dod2 is None

        # Verify identical per-patient offset and matching keys/multiplicities across all tables.
        plain_conds = db_plain.execute(
            "SELECT patient_id, encounter_id, start, stop FROM conditions ORDER BY patient_id, encounter_id"
        ).fetchall()
        shift_conds = db_shift.execute(
            "SELECT patient_id, encounter_id, start, stop FROM conditions ORDER BY patient_id, encounter_id"
        ).fetchall()
        assert len(plain_conds) == len(shift_conds) == 14
        for (pid1, e1_id, s1, e1), (pid2, e2_id, s2, e2) in zip(
            plain_conds, shift_conds, strict=True
        ):
            assert pid1 == pid2 and e1_id == e2_id
            assert (s2 - s1).days == offsets[pid1]
            assert (e2 - e1).days == offsets[pid1] if e1 is not None else e2 is None

        plain_meds = db_plain.execute(
            "SELECT patient_id, encounter_id, start, stop, age_at_start FROM medications ORDER BY patient_id, encounter_id"
        ).fetchall()
        shift_meds = db_shift.execute(
            "SELECT patient_id, encounter_id, start, stop, age_at_start FROM medications ORDER BY patient_id, encounter_id"
        ).fetchall()
        assert len(plain_meds) == len(shift_meds) == 14
        for (pid1, e1_id, s1, e1, age1), (pid2, e2_id, s2, e2, age2) in zip(
            plain_meds, shift_meds, strict=True
        ):
            assert pid1 == pid2 and e1_id == e2_id
            assert (s2 - s1).days == offsets[pid1]
            assert (e2 - e1).days == offsets[pid1] if e1 is not None else e2 is None
            assert age1 == age2

        plain_obs = db_plain.execute(
            "SELECT patient_id, encounter_id, date FROM observations ORDER BY patient_id, encounter_id"
        ).fetchall()
        shift_obs = db_shift.execute(
            "SELECT patient_id, encounter_id, date FROM observations ORDER BY patient_id, encounter_id"
        ).fetchall()
        assert len(plain_obs) == len(shift_obs) == 14
        for (pid1, e1_id, d1), (pid2, e2_id, d2) in zip(
            plain_obs, shift_obs, strict=True
        ):
            assert pid1 == pid2 and e1_id == e2_id
            assert (d2 - d1).days == offsets[pid1]


def _check_private_count(out, expected):
    # The public result would expose a small difference from the patient total.
    from clinical.query_sql import research_count
    with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
        assert research_count(db) == expected
