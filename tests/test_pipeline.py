import secrets
import sys
from types import SimpleNamespace

import duckdb
import pytest

from clinical.pipeline import build, generic, run


@pytest.fixture
def data(tmp_path):
    files = {
        "patients": """Id,BIRTHDATE,DEATHDATE,FIRST,ADDRESS,GENDER
secretPerson,2002/01/02,,SecretName,SecretStreet,F
young,2002-01-03,,,,
other,1990-01-01,,,,
fixtureConflictID,2000-01-01,,,,
fixtureConflictID,2001-01-01,,,,
bad,2000-01-01,2023-02-29,,,
""",
        "conditions": """START,PATIENT,CODE,DESCRIPTION
2024-01-01,secretPerson,44054006,SecretName
2024-01-01, secretPerson ,44054006,SecretName
2020-01-01,young,44054006,
2020-01-01,other,44054006,
2020-01-01,fixtureConflictID,44054006,
03/04/2020,fixtureMissingID,1,
""",
        "medications": """START,PATIENT,DESCRIPTION,ENCOUNTER
2020-01-02T23:59:59.04-0800,secretPerson,Glucophage XR,secretVisit
2020-01-02,young,500 MG Metformin Oral Tablet,
2021-01-02,young,Riomet,
2020-01-02,other,Metformin / sitagliptin,
""",
        "observations": """DATE,PATIENT,CODE,VALUE,UNITS,ENCOUNTER
2020-01-03T00:01+09:00,secretPerson,4548-4,40,mmol/mol,secretVisit
2022-01-03,young,4548-4,7,%,
2020-01-02,other,4548-4,8,%,
2020-01-03,other,4548-4,5.7,percent,
2020-01-04,other,4548-4,9,mg/dL,
2020-01-05,other,4548-4,NaN,%,
2020-01-06,other,4548-4, ,%,
2020-01-07,other,2339-0,5,mmol/L,
"""}
    for table, content in files.items():
        (tmp_path / f"{table}.csv").write_text(content)
    return tmp_path


def test_pipeline(data):
    salt = secrets.token_hex()
    for shift in (False, True):
        out = data / str(shift)
        audit, count = build(data, out, salt, shift)
        assert count == 1
        assert audit["tables"]["patients"]["accepted"] == 3
        with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
            assert db.execute("select reason from rejected order by source_table,row_number").fetchall() == [
                (r,) for r in ("duplicate", "unknown_patient", "invalid_date", "invalid_hba1c_unit",
                               "non_numeric_observation", "missing_required_field",
                               "conflicting_patient_id", "conflicting_patient_id", "invalid_date")]
            row = db.execute("""select patient_id, birthdate-date '2002-01-02',
                start-date '2020-01-02', date-date '2020-01-03', age_at_start,
                c.diagnosis-date '2024-01-01' from patients join medications using(patient_id)
                join observations using(patient_id, encounter_id) join
                (select patient_id,start as diagnosis from conditions) c using(patient_id)
                """).fetchone()
            assert row[1] == row[2] == row[3] == row[5]
            assert bool(row[1]) == shift and row[4] == 18
            if shift:
                assert row[0] == original
            original = row[0]
        for file in out.iterdir():
            for private in (salt, "secretPerson", "SecretName", "SecretStreet", "secretVisit"):
                assert private.encode() not in file.read_bytes()


@pytest.mark.parametrize("answer", [1, 2])
def test_publication(data, monkeypatch, answer):
    monkeypatch.setitem(sys.modules, "clinical.crosscheck",
                        SimpleNamespace(cohort_from_raw=lambda path: {"secretPerson" if answer == 1 else "other"}))
    monkeypatch.setitem(sys.modules, "clinical.report",
                        SimpleNamespace(write_report=lambda *args: None))
    out = data / "results"
    if answer == 2:
        with pytest.raises(ArithmeticError):
            run(data, out, secrets.token_hex())
        assert not out.exists()
    else:
        out.mkdir()
        assert run(data, out, secrets.token_hex()) == dict(
            duckdb_count=None, pandas_count=None, match=True, suppressed=True)
        assert out.stat().st_mode & 0o077 == 0
        assert all(f.stat().st_mode & 0o077 == 0 for f in out.iterdir())
        with pytest.raises(ValueError):
            run(data, out, secrets.token_hex())


def test_empty_salt(data):
    with pytest.raises(ValueError):
        build(data, data / "empty", "")


def test_units_and_rejection_precedence(data):
    with (data / "observations.csv").open("a") as stream:
        stream.write("""2020-01-01,other,29463-7,10,lb,
2020-01-01,other,8310-5,32,F,
2020-01-01,other,4548-4,-2,%,
2020-01-01,unknown,4548-4,-2,%,
2020-01-01,unknown,4548-4,-2,%,
""")
    out = data / "units"
    build(data, out, secrets.token_hex())
    with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
        values = dict(db.execute("select units,value::double from observations where code!='4548-4'").fetchall())
        assert values == pytest.approx({"kg": 4.5359237, "C": 0, "mg/dL": 90.091})
        assert db.execute("select reason from rejected where row_number>=11 order by row_number").fetchall() == [
            ("invalid_hba1c_value",), ("unknown_patient",), ("duplicate",)]


@pytest.mark.parametrize("description,expected", [
    ("120 ACTUAT Fluticasone propionate 0.044 MG/ACTUAT Metered Dose Inhaler", "fluticasone propionate"),
    ("NDA020503 200 ACTUAT Albuterol 0.09 MG/ACTUAT", "albuterol"),
    ("24 HR Donepezil hydrochloride 10 MG / Memantine hydrochloride 28 MG", "donepezil / memantine"),
    ("24hr nicotine transdermal patch", "nicotine"),
    ("Carbamazepine[Tegretol]", "carbamazepine"),
    ("Sitagliptin / Metformin hydrochloride 500 MG", "metformin"),
    ("Nonmetformin 10 MG", "nonmetformin"),
])
def test_generic(description, expected):
    assert generic(description) == expected


def test_categories_blanks_and_units(data):
    units = {"33914-3": ("mL/min", "mL/min/{1.73_m2}"), "10834-0": ("g/L", "g/dL")}
    units.update(dict.fromkeys(["1742-6", "6768-6", "1920-8"], ("[iU]/L", "U/L")))
    with (data / "observations.csv").open("a") as stream:
        for code, pair in units.items():
            for unit in pair:
                stream.write(f"2020-01-01,other,{code},10,{unit},\n")
        stream.write("""2020-01-01,other,72166-2, Never smoker ,PrivateUnit,visit
2020-01-01,other,5794-3,Blood in urine (finding),  ,visit
2020-01-01,other,72166-2,Former smoker PrivateText,,
2020-01-01,other,4548-4,Never smoker,%,
""")
    out = data / "categories"
    audit, count = build(data, out, secrets.token_hex())
    assert count == 1
    assert {r["table"]: r["rows"] for r in audit["rules"] if r["rule"] == "blank_retained"} == {
        "patients": 3, "conditions": 2, "medications": 3, "observations": 15}
    with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
        for code, (_, unit) in units.items():
            assert db.execute("select units,value::double from observations where code=? order by 2",
                              [code]).fetchall() == [(unit, 1 if code == "10834-0" else 10), (unit, 10)]
        assert db.execute("select value from observations where units is null order by value").fetchall() == [
            ("Blood in urine (finding)",), ("Never smoker",)]
        assert db.execute("select count(*) from rejected where reason='non_numeric_observation'").fetchone() == (3,)
    for file in out.iterdir():
        assert b"Private" not in file.read_bytes()


@pytest.mark.parametrize("brand", [
    "Janumet", "Glucovance", "Actoplus", "Synjardy", "Invokamet",
    "Xigduo", "Kombiglyze", "Jentadueto", "Kazano", "Prandimet",
])
def test_metformin_combination_brands(brand):
    assert generic(f"Oral Tablet [{brand}]") == "metformin"


def test_validation_and_audit(data):
    with (data / "patients.csv").open("a") as stream:
        stream.write("young,,,,,\nother2,2000-01-01,1999-01-01,,,\n")
    (data / "medications.csv").write_text("""START,PATIENT,DESCRIPTION,CODE,STOP
2019-01-01,secretPerson,,860975,invalid
2020-01-02,secretPerson,Metformin,860975,
2018-01-01,other,no metformin,860975,2017-01-01
２０１８-01-01,other,Metformin,860975,
""")
    with (data / "observations.csv").open("a") as stream:
        stream.write("""2020-01-03,other,4548-4,5_9,%,
2020-01-03,other,2339-0,1e308,mmol/L,
2020-01-03,other,29463-7,60000,g,
2020-01-03,other,29463-7,80,,
2020-01-03,other,123,1,PrivateName,
2020-01-03,other,10834-0,2.4,g/L,
2020-01-03,other,2885-2,75,g/dL,
2020-01-03,\u00a0other\u2003,2885-2,+2.e1,g/dL,
""")
    out = data / "checked"
    audit, count = build(data, out, secrets.token_hex())
    assert count == 0
    assert audit["tables"]["medications"]["accepted"] == 3
    assert audit["tables"]["patients"]["accepted"] == 3
    rules = {r["rule"]: r["rows"] for r in audit["rules"] if r["rows"]}
    for rule in ("conversion_overflow", "invalid_stop_cleared", "death_before_birth",
                 "stop_before_start", "metformin_code_conflict", "suspected_globulin_mislabel",
                 "suspected_protein_mislabel"):
        assert rules[rule] == 1
    assert rules["unsupported_unit"] == 2
    with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
        assert db.execute("select count(*) from medications where drug='metformin' and stop is null").fetchone() == (2,)
        assert db.execute("select value::double from observations where units in ('kg','g/dL') order by 1").fetchall() == [
            (2.4,), (7.5,), (20.0,), (60.0,)]
        assert not db.execute("select * from information_schema.columns where column_name<>lower(column_name)").fetchall()


def test_output_under_symlinked_parent(data):
    parent = data / "parent"
    parent.mkdir()
    link = data / "link"
    link.symlink_to(parent)
    run(data, link / "out", secrets.token_hex())
    assert (parent / "out" / "clinical.duckdb").is_file()


def test_invalid_inputs(data):
    out = data / "link"
    out.symlink_to(data)
    with pytest.raises(ValueError, match="symbolic"):
        run(data, out, secrets.token_hex())
    with pytest.raises(ValueError, match="salt"):
        run(data, data / "unused", " \t")
    (data / "patients.csv").write_text("Id\nprivate\n")
    with pytest.raises(ValueError, match="required columns"):
        build(data, data / "bad", secrets.token_hex())


def test_shift_range(data):
    (data / "patients.csv").write_text("Id,BIRTHDATE,DEATHDATE\np,0001-01-01,9999-12-31\n")
    with pytest.raises(ValueError, match="Shifted date"):
        build(data, data / "boundary", secrets.token_hex(), True)


def test_drug_round_trip():
    for phrase in ("no metformin", "without metformin", "non-metformin"):
        assert generic(phrase) != "metformin"
    for raw, expected in [
        ("Losartan Potassium", "losartan"),
        ("Levothyroxine Sodium", "levothyroxine"),
        ("Acetaminophen/Hydrocodone", "acetaminophen / hydrocodone"),
        ("Albuterol 2 MG/ML", "albuterol"),
    ]:
        assert generic(raw) == generic(expected) == expected


def test_dashboard(data):
    from fastapi.testclient import TestClient
    from clinical.api import create_app

    out = data / "published"
    salt = secrets.token_hex()
    run(data, out, salt, shift=True)
    path = out / "clinical.duckdb"
    client = TestClient(create_app(path))
    response = client.get("/api/dashboard")
    summary = response.json()
    for secret in (salt, "secretPerson", "SecretName", "secretVisit", "2002-01-02", '"patient_id":'):
        assert secret not in response.text
    assert summary["privacy"]["scan"]["files_checked"] == len(list(out.iterdir()))
    assert summary["stages"][-1]["rows"] is None
    assert all(step["suppressed"] and step["count"] is None for step in summary["research"]["funnel"])
    assert summary["research"]["verification"] == dict(
        duckdb=None, pandas=None, raw_sql=None, match=True, verified=True, suppressed=True)
    assert summary["date_shift"] == dict(output_shifted=True, shifted_count=None, unshifted_count=None,
                                         suppressed=True, match=True, available=True)
    assert summary["quality"]["hba1c_units"]["after"] == [{"unit": "%", "rows": 4}]
    assert client.get("/api/options").json()["labs"] == []
    with duckdb.connect(str(path)) as db:
        db.execute("""INSERT INTO observations (patient_id,code,units)
                      SELECT i::VARCHAR,'4548-4','%' FROM range(10) t(i)""")
    opts = client.get("/api/options").json()
    assert opts["labs"] == [dict(value="4548-4", label="HbA1c", unit="%")]
    assert opts["conditions"] == opts["drugs"] == []
    (out / "dashboard.json").unlink()
    assert client.get("/api/dashboard").status_code == 503


def test_reviewed_products(data):
    from clinical.crosscheck import normalize_drug

    for raw, expected in [
        ("Crestor 10 MG / Plavix 75 MG", "rosuvastatin / clopidogrel"),
        ("Humalog 100 UNT/ML", "insulin lispro"),
        ("Oral Tablet [Trijardy XR]", "metformin"),
        ("Jardiance", "empagliflozin"),
    ]:
        assert generic(raw) == normalize_drug(raw) == expected
    for raw in ("w/o Trijardy", "Segluromet-free", "non-Qternmet"):
        assert generic(raw) != "metformin"

    (data / "medications.csv").write_text("""START,PATIENT,DESCRIPTION,CODE
2020-01-02,secretPerson,,314076
2020-01-02,other,,197361
2020-01-02,young,Crestor,314077
2020-01-02,young,,999999
""")
    out = data / "products"
    build(data, out, secrets.token_hex())
    with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
        assert dict(db.execute("select code, drug from medications").fetchall()) == {
            "314076": "lisinopril", "197361": "amlodipine",
            "314077": "rosuvastatin", "999999": None,
        }
