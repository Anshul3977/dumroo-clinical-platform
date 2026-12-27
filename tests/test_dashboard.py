import json
import secrets

import duckdb
import pytest
from fastapi.testclient import TestClient

from clinical import dashboard
from clinical.api import create_app
from clinical.pipeline import PipelineError, run


@pytest.fixture
def source(tmp_path):
    ids = [f"privateSubject{i}" for i in range(10)]
    files = {
        "patients": ["Id,BIRTHDATE,FIRST", *[f"{p},1980-01-01,PrivateName" for p in ids],
                     "noBirth, ,"],
        "conditions": ["START,PATIENT,CODE,DESCRIPTION",
                       *[f"2020-01-01,{p},59621000,PrivateText" for p in ids]],
        "medications": ["START,PATIENT,CODE,DESCRIPTION",
                        *[f"2020-01-01,{p},,Metformin" for p in ids],
                        *[f"2020-01-02,{p},,PrivateText" for p in ids],
                        "2020-01-03,privateSubject0, , "],
        "observations": ["DATE,PATIENT,CODE,VALUE,UNITS",
                         *[f"2021-01-01,{p},4548-4,7,percent" for p in ids],
                         "2021-01-01,privateSubject0,4548-4,7,percent",
                         "2021-01-02,privateSubject0,4548-4,-1,%",
                         "2021-01-03,privateSubject0,718-7,10,g/dL"],
    }
    for table, rows in files.items():
        (tmp_path / f"{table}.csv").write_text("\n".join(rows) + "\n")
    return tmp_path


@pytest.fixture
def published(source):
    out = source / "published"
    run(source, out, secrets.token_hex())
    return out, TestClient(create_app(out / "clinical.duckdb"))


def test_quality_and_privacy(published):
    out, client = published
    response = client.get("/api/dashboard")
    obj = response.json()
    assert obj["privacy"]["scan"]["logical_tables_checked"] == 7
    assert obj["privacy"]["scan"]["files_checked"] == len(list(out.iterdir()))
    assert obj["research"]["funnel"][0]["count"] == 10
    assert obj["research"]["funnel"][-1]["count"] is None
    assert obj["research"]["verification"]["suppressed"]
    query = next(s for s in obj["stages"] if s["key"] == "query")
    assert query["description"] == "Patients meeting the HbA1c criterion"
    assert query["rows"] is None and query["suppressed"]
    assert obj["date_shift"]["shifted_count"] is None
    quality = obj["quality"]
    required = {r["table"]: r for r in quality["required_completeness"]}
    assert required["patients"]["completeness_pct"] == pytest.approx(1000/11)
    assert required["medications"]["missing_rows"] == 1
    first = next(r for r in quality["optional_missingness"] if r["field"] == "first")
    assert (first["missing_rows"], first["rows"]) == (1, 11)
    assert quality["conversion_breakdown"] == [
        dict(source_unit="percent", target_unit="%", rows=10)]
    assert quality["hba1c_units"]["exclusions"] == [
        dict(reason="duplicate", rows=1), dict(reason="invalid_hba1c_value", rows=1)]
    options = client.get("/api/options")
    for token in ("PrivateName", "PrivateText", "privateSubject", "1980-01-01"):
        assert token not in response.text + options.text
    assert options.json()["labs"] == [dict(value="4548-4", label="HbA1c", unit="%")]
    assert options.json()["drugs"] == [dict(value="metformin", label="Metformin")]
    assert client.get("/counts?condition=59621000").json() == {"count": 10}
    for url in ("/research", "/counts?lab=718-7", "/counts?lab=4548-4&op=gt&value=20"):
        assert client.get(url).status_code == 403


@pytest.mark.parametrize("filename", ["scan.json", "dashboard.json"])
def test_unbound(published, filename):
    out, client = published
    path = out / filename
    obj = json.loads(path.read_text())
    obj["build_id"] = "another-build"
    path.write_text(json.dumps(obj))
    response = client.get("/api/dashboard")
    assert response.status_code == 409 and "verified" not in response.text
    path.unlink()
    assert client.get("/api/dashboard").status_code == 503
    assert client.get("/api/options").status_code == 200


def test_static_and_unavailable(tmp_path):
    client = TestClient(create_app(tmp_path / "absent.duckdb"))
    assert client.get("/api/options").status_code == 503
    assert client.get("/api/dashboard").status_code == 503
    assert "text/html" in client.get("/").headers["content-type"]
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/%2e%2e/api.py").status_code == 404


@pytest.mark.parametrize("artifact", ["dashboard.json", "logical"])
def test_scan_blocks_promotion(source, monkeypatch, artifact):
    scan = dashboard.scan

    def inject(out, identifiers, build_id):
        if artifact == "logical":
            with duckdb.connect(str(out / "clinical.duckdb")) as db:
                db.execute("CREATE TABLE extra AS SELECT 'PrivateName' AS sentinel")
            # Make the logical export the only searchable copy.
            original = dashboard.subprocess.run

            def logical_only(args, **kwargs):
                return original([p for p in args if str(p) != str(out / "clinical.duckdb")], **kwargs)

            monkeypatch.setattr(dashboard.subprocess, "run", logical_only)
        else:
            (out / artifact).write_text('{"sentinel":"PrivateName"}')
        scan(out, identifiers, build_id)

    monkeypatch.setattr(dashboard, "scan", inject)
    with pytest.raises(PipelineError, match="Privacy scan failed"):
        run(source, source / "published", secrets.token_hex())
    assert not (source / "published").exists()


def test_changed_database_and_legacy_schema(published):
    out, client = published
    path = str(out / "clinical.duckdb")
    with duckdb.connect(path) as db:
        db.execute("UPDATE dashboard_build SET build_id = uuid()::VARCHAR")
    assert client.get("/api/dashboard").status_code == 409
    with duckdb.connect(path) as db:
        db.execute("DROP TABLE dashboard_build")
    assert client.get("/api/dashboard").status_code == 503
    assert client.get("/counts?condition=59621000").json() == {"count": 10}


@pytest.mark.parametrize("fallback", [False, True])
def test_literal_binary_scan(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(dashboard.shutil, "which", lambda _: None)
    with duckdb.connect(str(tmp_path / "clinical.duckdb")) as db:
        db.execute("CREATE TABLE sample(x VARCHAR)")
    path = tmp_path / "binary"
    tokens = {b"Abcd", b"Abcd.*\x00\nEnd", b"Z.*[xyz]"}
    path.write_bytes(b"abcd Z123x")
    dashboard.scan(tmp_path, tokens, "build")
    for token in tokens:
        path.write_bytes(b"\xff" * (2**20 - 2) + token)
        with pytest.raises(PipelineError, match="Privacy scan failed"):
            dashboard.scan(tmp_path, {token}, "build")


def test_scanner_error_blocks_publication(source, monkeypatch):
    original = dashboard.subprocess.run

    def fail_scan(args, **kwargs):
        if "input" in kwargs:
            return dashboard.subprocess.CompletedProcess(args, 2)
        return original(args, **kwargs)

    monkeypatch.setattr(dashboard.subprocess, "run", fail_scan)
    with pytest.raises(PipelineError, match="Privacy scan failed"):
        run(source, source / "published", secrets.token_hex())
    assert not (source / "published").exists()


@pytest.mark.parametrize("dashboard_first", [True, False])
def test_dashboard_reserves_cohorts_before_exploration(source, dashboard_first):
    # Ten hypertension patients are one short of the published total and funnel.
    with (source / "patients.csv").open("a") as patients:
        patients.write("extraSubject,1980-01-01,PrivateName\n")
    with (source / "medications.csv").open("a") as meds:
        meds.write("2020-01-01,extraSubject,,Metformin\n")
    out = source / "published"
    run(source, out, secrets.token_hex())
    client = TestClient(create_app(out / "clinical.duckdb"))
    if dashboard_first:
        assert client.get("/api/dashboard").status_code == 200
    response = client.get("/counts?condition=59621000")
    assert response.status_code == 403
    assert response.json() == {"detail": "Count suppressed for privacy"}
    assert client.get("/api/dashboard").status_code == 200


def test_empty_build(published):
    out, client = published
    with duckdb.connect(str(out / "clinical.duckdb")) as db:
        db.execute("DELETE FROM dashboard_build")
    for url in ("/api/dashboard", "/research", "/counts?drug=metformin"):
        assert client.get(url).status_code == 503


def test_nested_difference(source):
    with (source / "patients.csv").open("a") as patients:
        patients.write("extraSubject,1980-01-01,PrivateName\n")
    with (source / "conditions.csv").open("a") as conditions:
        for i in range(10):
            conditions.write(f"2020-01-01,privateSubject{i},44054006,Diabetes\n")
    out = source / "published"
    result = run(source, out, secrets.token_hex())
    assert result["suppressed"] and result["duckdb_count"] is None
    client = TestClient(create_app(out / "clinical.duckdb"))
    obj = json.loads((out / "dashboard.json").read_text())
    assert [s["count"] for s in obj["research"]["funnel"]] == [11, None, None, None]
    assert obj["research"]["verification"]["duckdb"] is None
    assert obj["date_shift"]["shifted_count"] is None
    assert obj["stages"][-1]["rows"] is None
    assert client.get("/api/dashboard").json()["research"] == obj["research"]
    for url in ("/research", "/counts?drug=metformin", "/counts?drug=unknown"):
        response = client.get(url)
        assert response.status_code == 403
        assert response.json() == {"detail": "Count suppressed for privacy"}
