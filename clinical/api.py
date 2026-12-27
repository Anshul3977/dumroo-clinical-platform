"""Privacy-preserving FastAPI count service over the clean DuckDB store.

Endpoints:
  - GET /health   -> {"status": "ok"}
  - GET /research -> {"count": N} if approved, else HTTP 403 suppressed
  - GET /counts   -> {"count": N} if approved, else HTTP 403 suppressed

Security invariants:
  - DuckDB is opened read-only per request and closed immediately afterward.
  - All user filter values use parameterized SQL; comparison operators come from
    a fixed allowlist dict.
  - Counts strictly below 10 (including 0) are suppressed with HTTP 403.
  - Unknown query parameters, duplicate query keys, and invalid combinations
    return a generic HTTP 422 response that never echoes user input.
"""

from __future__ import annotations

from collections import deque
from threading import Lock
from time import time
import json
import math
import os
import pathlib
import re
from typing import Callable

import duckdb
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from starlette.exceptions import HTTPException as StarletteHTTPException

from . import terminology
from clinical.pipeline import generic as canonicalize_drug

from .funnel import MIN_CELL_SIZE, visible_counts
SUPPRESSED_DETAIL = "Count suppressed for privacy"
INVALID_PARAMS_DETAIL = "Invalid query parameters"
UNIT_CONFLICT_DETAIL = "Incompatible or noncanonical lab units"
DB_UNAVAILABLE_DETAIL = "Database unavailable"
INTERNAL_ERROR_DETAIL = "Internal server error"

ALLOWED_COUNTS_PARAMS = frozenset({"condition", "drug", "lab", "op", "value"})
OP_MAP: dict[str, str] = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "eq": "=",
}
MAX_PARAM_LEN = 200
_NUMERIC_PATTERN = r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
_NUMERIC_RE = re.compile(_NUMERIC_PATTERN)
_WS_RE = re.compile(r"\s+")

CANONICAL_LAB_UNITS: dict[str, str] = {
    "4548-4": "%",
    "2339-0": "mg/dL",
    "2345-7": "mg/dL",
    "1558-6": "mg/dL",
    "29463-7": "kg",
    "8310-5": "C",
    "33914-3": "mL/min/{1.73_m2}",
    "1742-6": "U/L",
    "6768-6": "U/L",
    "1920-8": "U/L",
    "10834-0": "g/dL",
    "2885-2": "g/dL",
}

_RESEARCH_SQL = f"""
WITH metformin_rows AS (
    SELECT patient_id, start, age_at_start
    FROM medications
    WHERE LOWER(drug) = 'metformin'
),
first_metformin AS (
    SELECT
        patient_id,
        MIN(start) AS first_start,
        ARG_MIN(age_at_start, start) AS age_at_first_start
    FROM metformin_rows
    GROUP BY patient_id
),
diabetes_patients AS (
    SELECT DISTINCT patient_id
    FROM conditions
    WHERE code = '44054006'
),
elevated_hba1c AS (
    SELECT DISTINCT o.patient_id
    FROM observations o
    JOIN first_metformin fm ON fm.patient_id = o.patient_id
    WHERE o.code = '4548-4'
      AND LOWER(TRIM(o.units)) IN ('%', 'percent')
      AND regexp_full_match(TRIM(o.value), '{_NUMERIC_PATTERN}')
      AND isfinite(TRY_CAST(TRIM(o.value) AS DOUBLE))
      AND TRY_CAST(TRIM(o.value) AS DOUBLE) > 5.7
      AND o.date > fm.first_start
)
SELECT DISTINCT fm.patient_id
FROM first_metformin fm
JOIN patients p ON p.patient_id = fm.patient_id
JOIN diabetes_patients d ON d.patient_id = fm.patient_id
JOIN elevated_hba1c h ON h.patient_id = fm.patient_id
WHERE fm.age_at_first_start >= 18
"""


def _invalid_params_response() -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": INVALID_PARAMS_DETAIL})


def _members(db, sql, params=()):
    return frozenset(row[0] for row in db.execute(sql, params).fetchall())


class ReleaseHistory:
    """One atomic decision for a count or an entire dashboard funnel."""

    def __init__(self):
        self._lock = Lock()
        self._released = set()
        self._audit = deque(maxlen=1024)

        self._seeded_builds = {}

    def seed_dashboard(self, db):
        # Legacy count-only databases have no published dashboard.
        if not db.execute("SELECT 1 FROM information_schema.tables WHERE table_name='dashboard_build'").fetchone():
            return
        row = db.execute("SELECT build_id FROM dashboard_build").fetchone()
        if not row or not row[0]:
            raise ValueError("Missing dashboard build")
        build_id = row[0]
        with self._lock:
            if build_id not in self._seeded_builds:
                cohorts = _dashboard_cohorts(db)
                counts = visible_counts(map(len, cohorts))
                self._released.update(c for c, n in zip(cohorts, counts) if n is not None)
                self._seeded_builds[build_id] = counts
            return self._seeded_builds[build_id]

    def allow(self, route, cohorts):
        with self._lock:
            pending = set()
            for cohort in cohorts:
                if len(cohort) < MIN_CELL_SIZE:
                    self._audit.append((time(), route, "small"))
                    return False
                if cohort in self._released or cohort in pending:
                    continue
                for prior in self._released | pending:
                    if any(0 < size < MIN_CELL_SIZE for size in
                           (len(prior - cohort), len(cohort - prior))):
                        self._audit.append((time(), route, "difference"))
                        return False
                pending.add(cohort)
            self._released.update(pending)
            self._audit.append((time(), route, "released"))
            return True

    def response(self, route, cohort):
        if self.allow(route, [cohort]):
            return JSONResponse({"count": len(cohort)})
        return JSONResponse({"detail": SUPPRESSED_DETAIL}, status_code=403)


def _dashboard_cohorts(db):
    adults = _members(db, """
        SELECT patient_id FROM medications WHERE drug='metformin'
        GROUP BY patient_id HAVING arg_min(age_at_start,start)>=18
    """)
    diabetes = _members(db, "SELECT patient_id FROM conditions WHERE code='44054006'")
    # Even the quality table gives the accepted patient total.
    return [_members(db, "SELECT patient_id FROM patients"), adults,
            adults & diabetes, _members(db, _RESEARCH_SQL)]


def _clean_text_param(raw: str) -> str | None:
    if len(raw) > MAX_PARAM_LEN or "\x00" in raw:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    return stripped


def _parse_finite_float(raw: str) -> float | None:
    stripped = raw.strip()
    if len(stripped) > MAX_PARAM_LEN or not _NUMERIC_RE.match(stripped):
        return None
    try:
        parsed = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _parse_counts_query(
    request: Request,
) -> tuple[str | None, str | None, str | None, str, float | None] | None:
    """Validate and extract /counts query parameters without echoing inputs.

    Returns (condition, drug, lab, op, value) on success, or None on any violation.
    """
    params = request.query_params
    seen_keys: set[str] = set()
    for key in params.keys():
        if key not in ALLOWED_COUNTS_PARAMS:
            return None
        if len(params.getlist(key)) != 1:
            return None
        seen_keys.add(key)

    condition: str | None = None
    if "condition" in seen_keys:
        condition = _clean_text_param(params["condition"])
        if condition is None:
            return None

    drug: str | None = None
    if "drug" in seen_keys:
        drug = _clean_text_param(params["drug"])
        if drug is None:
            return None

    lab: str | None = None
    if "lab" in seen_keys:
        lab = _clean_text_param(params["lab"])
        if lab is None:
            return None

    op = "gt"
    has_op = "op" in seen_keys
    if has_op:
        raw_op = _clean_text_param(params["op"])
        if raw_op is None:
            return None
        raw_op = raw_op.lower()
        if raw_op not in OP_MAP:
            return None
        op = raw_op

    value: float | None = None
    has_value = "value" in seen_keys
    if has_value:
        value = _parse_finite_float(params["value"])
        if value is None:
            return None

    # Require at least one entity filter.
    if condition is None and drug is None and lab is None:
        return None

    # value and explicit op are only valid when combined with lab.
    if (has_value or has_op) and lab is None:
        return None
    if has_op and not has_value:
        return None

    return (condition, drug, lab, op, value)


def _resolve_drug_param(con: duckdb.DuckDBPyConnection, raw_drug: str) -> str | None:
    """Match an exact stored drug name case-insensitively (trimmed and whitespace-
    collapsed) first; otherwise fall back to clinical.pipeline.generic.
    """
    collapsed = _WS_RE.sub(" ", raw_drug).strip().lower()
    if not collapsed:
        return None
    row = con.execute(
        "SELECT 1 FROM medications WHERE LOWER(drug) = ? LIMIT 1",
        [collapsed],
    ).fetchone()
    if row is not None:
        return collapsed
    canonical = canonicalize_drug(raw_drug).strip().lower()
    return canonical or None


def _has_incompatible_lab_units(con: duckdb.DuckDBPyConnection, lab: str) -> bool:
    """Return True if numeric observations for `lab` have mixed distinct units
    or if a known lab code uses a noncanonical unit (treating literal 'null' as missing).
    """
    rows = con.execute(
        f"""
        SELECT DISTINCT
            CASE
                WHEN units IS NULL OR LOWER(TRIM(units)) IN ('', 'null') THEN NULL
                ELSE LOWER(TRIM(units))
            END AS norm_unit
        FROM observations
        WHERE code = ?
          AND regexp_full_match(TRIM(value), '{_NUMERIC_PATTERN}')
          AND isfinite(TRY_CAST(TRIM(value) AS DOUBLE))
        """,
        [lab],
    ).fetchall()
    unit_set = {r[0] for r in rows}
    if not unit_set:
        return False
    if len(unit_set) > 1:
        return True
    canonical = CANONICAL_LAB_UNITS.get(lab)
    if canonical is not None:
        only_unit = next(iter(unit_set))
        if only_unit is None or only_unit != canonical.lower():
            return True
    return False


def _open_readonly(db_path: pathlib.Path | None) -> duckdb.DuckDBPyConnection:
    if db_path is None or not db_path.is_file():
        raise FileNotFoundError("Database file not available")
    return duckdb.connect(str(db_path), read_only=True)


def _build_app(db_path_provider: Callable[[], pathlib.Path | None]) -> FastAPI:
    history = ReleaseHistory()
    app = FastAPI(title="Mini Clinical Data Platform Count API", docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Never echo user inputs from FastAPI's default validation error payload.
        return _invalid_params_response()

    @app.exception_handler(StarletteHTTPException)
    async def _http_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(status_code=exc.status_code, content={"detail": detail})

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500, content={"detail": INTERNAL_ERROR_DETAIL}
        )

    web = pathlib.Path(__file__).with_name("web")
    if web.is_dir():
        app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def index():
        page = web / "index.html"
        if page.is_file():
            return FileResponse(page)
        return JSONResponse({"detail": "Dashboard assets unavailable"}, status_code=503)

    @app.get("/api/dashboard")
    def dashboard():
        path = db_path_provider()
        if path and path.is_file():
            try:
                obj = json.loads(path.with_name("dashboard.json").read_text())
                receipt = json.loads(path.with_name("scan.json").read_text())
                with _open_readonly(path) as db:
                    row = db.execute("SELECT build_id FROM dashboard_build").fetchone()
                    if not row or not row[0]:
                        raise ValueError("Missing dashboard build")
                    build_id = row[0]
                    counts = history.seed_dashboard(db)
                if not build_id or obj["build_id"] != build_id or receipt["build_id"] != build_id:
                    return JSONResponse({"detail": "Dashboard build mismatch"}, status_code=409)
                if receipt["scan"]["status"] == "passed":
                    if [s["count"] for s in obj["research"]["funnel"]] != counts:
                        return JSONResponse({"detail": "Dashboard build mismatch"}, status_code=409)
                    obj["privacy"]["scan"] = receipt["scan"]
                    return obj
            except (OSError, ValueError, KeyError, TypeError, duckdb.Error):
                pass
        return JSONResponse({"detail": "Dashboard metadata unavailable"}, status_code=503)

    @app.get("/api/options")
    def options():
        labels = {
            "conditions": {**terminology.CONDITIONS, "44054006": "Diabetes", "59621000": "Hypertension"},
            "drugs": {},
            "labs": {**terminology.OBSERVATIONS, "4548-4": "HbA1c", "2339-0": "Blood glucose", "2345-7": "Serum glucose",
                     "1558-6": "Fasting glucose", "29463-7": "Body weight", "8310-5": "Body temperature",
                     "33914-3": "Estimated GFR", "1742-6": "ALT", "6768-6": "Alkaline phosphatase",
                     "1920-8": "AST", "10834-0": "Globulin", "2885-2": "Total protein"},
        }
        result = {"operators": list(OP_MAP)}
        try:
            with _open_readonly(db_path_provider()) as db:
                for key, table, field in (("conditions", "conditions", "code"),
                                          ("drugs", "medications", "drug"),
                                          ("labs", "observations", "code")):
                    unit = "CASE WHEN count(DISTINCT coalesce(lower(units),''))=1 THEN min(units) END" if key == "labs" else "NULL"
                    rows = db.execute(f"""
                        SELECT {field}, {unit} FROM {table}
                        WHERE length({field}) BETWEEN 1 AND ?
                        GROUP BY 1 HAVING count(DISTINCT patient_id) >= ?
                    """, [MAX_PARAM_LEN, MIN_CELL_SIZE]).fetchall()
                    items = []
                    for value, units in rows:
                        if key == "drugs" and value not in terminology.DRUGS:
                            continue
                        if key != "drugs" and value not in labels[key] and not re.fullmatch(r"[0-9]+(?:-[0-9]+)?", value):
                            continue
                        label = value.capitalize() if key == "drugs" else labels[key].get(value, value)
                        item = dict(value=value, label=label)
                        if key == "labs":
                            item["unit"] = units
                        items.append(item)
                    result[key] = sorted(items, key=lambda i: (i["label"].casefold(), i["value"]))
        except (FileNotFoundError, duckdb.Error):
            return JSONResponse({"detail": DB_UNAVAILABLE_DETAIL}, status_code=503)
        return result

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/research")
    def research(request: Request) -> JSONResponse:
        if request.query_params:
            return _invalid_params_response()
        try:
            db_path = db_path_provider()
            with _open_readonly(db_path) as con:
                history.seed_dashboard(con)
                cohort = _members(con, _RESEARCH_SQL)
        except (FileNotFoundError, duckdb.IOException, ValueError):
            return JSONResponse(
                status_code=503, content={"detail": DB_UNAVAILABLE_DETAIL}
            )
        except duckdb.Error:
            return JSONResponse(
                status_code=500, content={"detail": INTERNAL_ERROR_DETAIL}
            )
        return history.response("research", cohort)

    @app.get("/counts")
    def counts(request: Request) -> JSONResponse:
        parsed = _parse_counts_query(request)
        if parsed is None:
            return _invalid_params_response()
        condition, raw_drug, lab, op, value = parsed

        try:
            db_path = db_path_provider()
            with _open_readonly(db_path) as con:
                drug: str | None = None
                if raw_drug is not None:
                    drug = _resolve_drug_param(con, raw_drug)
                    if drug is None:
                        return _invalid_params_response()

                if lab is not None and value is not None:
                    if _has_incompatible_lab_units(con, lab):
                        return JSONResponse(
                            status_code=409,
                            content={"detail": UNIT_CONFLICT_DETAIL},
                        )

                clauses: list[str] = []
                sql_params: list[str | float] = []

                if condition is not None:
                    clauses.append(
                        "EXISTS (SELECT 1 FROM conditions c "
                        "WHERE c.patient_id = p.patient_id AND c.code = ?)"
                    )
                    sql_params.append(condition)

                if drug is not None:
                    clauses.append(
                        "EXISTS (SELECT 1 FROM medications m "
                        "WHERE m.patient_id = p.patient_id AND LOWER(m.drug) = ?)"
                    )
                    sql_params.append(drug)

                if lab is not None:
                    if value is not None:
                        sql_op = OP_MAP[op]
                        clauses.append(
                            "EXISTS (SELECT 1 FROM observations o "
                            "WHERE o.patient_id = p.patient_id AND o.code = ? "
                            f"AND regexp_full_match(TRIM(o.value), '{_NUMERIC_PATTERN}') "
                            "AND isfinite(TRY_CAST(TRIM(o.value) AS DOUBLE)) "
                            f"AND TRY_CAST(TRIM(o.value) AS DOUBLE) {sql_op} ?)"
                        )
                        sql_params.append(lab)
                        sql_params.append(value)
                    else:
                        clauses.append(
                            "EXISTS (SELECT 1 FROM observations o "
                            "WHERE o.patient_id = p.patient_id AND o.code = ?)"
                        )
                        sql_params.append(lab)

                sql = (
                    "SELECT DISTINCT p.patient_id FROM patients p WHERE "
                    + " AND ".join(clauses)
                )
                history.seed_dashboard(con)
                cohort = _members(con, sql, sql_params)
        except (FileNotFoundError, duckdb.IOException, ValueError):
            return JSONResponse(
                status_code=503, content={"detail": DB_UNAVAILABLE_DETAIL}
            )
        except duckdb.Error:
            return JSONResponse(
                status_code=500, content={"detail": INTERNAL_ERROR_DETAIL}
            )
        return history.response("counts", cohort)

    return app


def create_app(db_path: str | pathlib.Path) -> FastAPI:
    """Create a FastAPI count API bound to the specified clean DuckDB file."""
    resolved = pathlib.Path(db_path)
    return _build_app(lambda: resolved)


def _lazy_env_db_path() -> pathlib.Path | None:
    env_val = os.environ.get("CLINICAL_DB", "").strip()
    return pathlib.Path(env_val) if env_val else None


# Module-level app reads CLINICAL_DB lazily at request time so importing never fails.
app: FastAPI = _build_app(_lazy_env_db_path)
