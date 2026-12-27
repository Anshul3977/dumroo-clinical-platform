"""Privacy-preserving FastAPI count service over the clean DuckDB store.

Endpoints:
  - GET /health   -> {"status": "ok"}
  - GET /research -> {"count": N} if N >= 10, else HTTP 403 suppressed
  - GET /counts   -> {"count": N} if N >= 10, else HTTP 403 suppressed

Security invariants:
  - DuckDB is opened read-only per request and closed immediately afterward.
  - All user filter values use parameterized SQL; comparison operators come from
    a fixed allowlist dict.
  - Counts strictly below 10 (including 0) are suppressed with HTTP 403.
  - Unknown query parameters, duplicate query keys, and invalid combinations
    return a generic HTTP 422 response that never echoes user input.
"""

from __future__ import annotations

import math
import os
import pathlib
import re
from typing import Callable

import duckdb
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from clinical.crosscheck import normalize_drug

MIN_CELL_SIZE = 10
SUPPRESSED_DETAIL = "Count suppressed: fewer than 10 patients"
INVALID_PARAMS_DETAIL = "Invalid query parameters"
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
_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")

_RESEARCH_SQL = """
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
      AND isfinite(TRY_CAST(o.value AS DOUBLE))
      AND TRY_CAST(o.value AS DOUBLE) > 5.7
      AND o.date > fm.first_start
)
SELECT COUNT(DISTINCT fm.patient_id)
FROM first_metformin fm
JOIN patients p ON p.patient_id = fm.patient_id
JOIN diabetes_patients d ON d.patient_id = fm.patient_id
JOIN elevated_hba1c h ON h.patient_id = fm.patient_id
WHERE fm.age_at_first_start >= 18
"""


def _invalid_params_response() -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": INVALID_PARAMS_DETAIL})


def _count_response(count: int) -> JSONResponse:
    if count < MIN_CELL_SIZE:
        return JSONResponse(status_code=403, content={"detail": SUPPRESSED_DETAIL})
    return JSONResponse(status_code=200, content={"count": int(count)})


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
        raw_drug = _clean_text_param(params["drug"])
        if raw_drug is None:
            return None
        drug = normalize_drug(raw_drug)
        if not drug:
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


def _open_readonly(db_path: pathlib.Path | None) -> duckdb.DuckDBPyConnection:
    if db_path is None or not db_path.is_file():
        raise FileNotFoundError("Database file not available")
    return duckdb.connect(str(db_path), read_only=True)


def _build_app(db_path_provider: Callable[[], pathlib.Path | None]) -> FastAPI:
    app = FastAPI(title="Mini Clinical Data Platform Count API")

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
                row = con.execute(_RESEARCH_SQL).fetchone()
                count = int(row[0]) if row and row[0] is not None else 0
        except (FileNotFoundError, duckdb.IOException):
            return JSONResponse(
                status_code=503, content={"detail": DB_UNAVAILABLE_DETAIL}
            )
        except duckdb.Error:
            return JSONResponse(
                status_code=500, content={"detail": INTERNAL_ERROR_DETAIL}
            )
        return _count_response(count)

    @app.get("/counts")
    def counts(request: Request) -> JSONResponse:
        parsed = _parse_counts_query(request)
        if parsed is None:
            return _invalid_params_response()
        condition, drug, lab, op, value = parsed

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
                    "AND isfinite(TRY_CAST(o.value AS DOUBLE)) "
                    f"AND TRY_CAST(o.value AS DOUBLE) {sql_op} ?)"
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
            "SELECT COUNT(DISTINCT p.patient_id) FROM patients p WHERE "
            + " AND ".join(clauses)
        )

        try:
            db_path = db_path_provider()
            with _open_readonly(db_path) as con:
                row = con.execute(sql, sql_params).fetchone()
                count = int(row[0]) if row and row[0] is not None else 0
        except (FileNotFoundError, duckdb.IOException):
            return JSONResponse(
                status_code=503, content={"detail": DB_UNAVAILABLE_DETAIL}
            )
        except duckdb.Error:
            return JSONResponse(
                status_code=500, content={"detail": INTERNAL_ERROR_DETAIL}
            )
        return _count_response(count)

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
