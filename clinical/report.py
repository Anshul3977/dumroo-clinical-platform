"""Aggregate data-quality report generator for the Mini Clinical Data Platform.

Produces data_quality.md strictly from allowlisted aggregate fields in `audit`
and `research`. Never includes patient-level rows, IDs, or salts.
"""

from __future__ import annotations

import pathlib
from typing import Any

MIN_CELL_SIZE = 10
_ALLOWED_ACTIONS = ("rejected", "removed", "transformed")
_REJECTION_ACTIONS = frozenset({"rejected", "removed"})
_EXPECTED_TABLE_ORDER = ("patients", "conditions", "medications", "observations")
_TOP_REASONS_LIMIT = 5

_RULE_RECOMMENDATIONS: dict[str, str] = {
    "duplicate": (
        "Deduplicate source extracts upstream and enforce idempotent primary-key "
        "checks before ingestion."
    ),
    "missing_required_field": (
        "Add required-field validation in the upstream extract and verify column "
        "mapping for blank or null identifiers, codes, values, and event dates."
    ),
    "invalid_date": (
        "Standardize exported dates to ISO-8601 (`YYYY-MM-DD` or timestamp with "
        "offset) and reject impossible or ambiguous local formats upstream."
    ),
    "conflicting_patient_id": (
        "Resolve duplicate or colliding patient identifiers in the master patient "
        "index before export; all rows for conflicting IDs are quarantined."
    ),
    "unknown_patient": (
        "Verify extract snapshots and referential integrity so every clinical row "
        "references an accepted record in `patients.csv`."
    ),
    "non_numeric_observation": (
        "Review whether safe, allowlisted categorical clinical observations can be "
        "retained without exposing identifiers rather than discarding all "
        "nonnumeric rows."
    ),
    "invalid_hba1c_value": (
        "Audit LOINC `4548-4` lab exports for zero, negative, sentinel, or "
        "nonfinite values and fix upstream analyzer formatting."
    ),
    "invalid_hba1c_unit": (
        "Require explicit UCUM units (`%` or `mmol/mol`) for HbA1c (`4548-4`) "
        "exports and remediate blank or unsupported unit strings."
    ),
    "unsupported_unit": (
        "Require canonical or supported convertible units for known lab codes "
        "upstream and remediate blank, literal `null`, or unrecognized unit strings."
    ),
    "invalid_stop_cleared": (
        "Fix invalid optional `STOP` timestamps in the upstream extract; rows "
        "with valid `START` dates are retained with `STOP` set to `NULL`."
    ),
}


def _safe_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    return 0


def _pct(part: int, total: int) -> str:
    if total <= 0:
        return "N/A"
    return f"{(part / total) * 100.0:.2f}%"


def _escape_md_cell(value: Any) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")
    return text.strip()


def _format_research_section(research: dict[str, Any]) -> list[str]:
    lines = ["## Research Question Cross-Check", ""]
    raw_duck = research.get("duckdb_count")
    raw_pandas = research.get("pandas_count")
    match = bool(research.get("match", False))
    suppressed = bool(research.get("suppressed", False))

    duck_val = raw_duck if isinstance(raw_duck, int) and not isinstance(raw_duck, bool) else None
    pandas_val = (
        raw_pandas
        if isinstance(raw_pandas, int) and not isinstance(raw_pandas, bool)
        else None
    )

    # Enforce suppression defensively even if caller omitted the flag.
    if (
        suppressed
        or duck_val is None
        or pandas_val is None
        or duck_val < MIN_CELL_SIZE
        or pandas_val < MIN_CELL_SIZE
    ):
        duck_display = "suppressed (< 10)"
        pandas_display = "suppressed (< 10)"
        note = (
            "Counts are suppressed because at least one count is missing or "
            "fewer than 10 patients."
        )
    else:
        duck_display = f"{duck_val:,}"
        pandas_display = f"{pandas_val:,}"
        note = "Both counts meet the minimum cell size (>= 10)."

    match_display = "Yes" if match else "No (MISMATCH)"
    lines.extend(
        [
            "| Metric | Value |",
            "| --- | --- |",
            f"| DuckDB Count | {duck_display} |",
            f"| Pandas Cross-Check Count | {pandas_display} |",
            f"| Implementations Match | {match_display} |",
            "",
            f"> {note}",
            "",
        ]
    )
    return lines


def _ordered_tables(tables_dict: dict[str, Any]) -> list[str]:
    present = [str(k) for k in tables_dict.keys()]
    ordered = [t for t in _EXPECTED_TABLE_ORDER if t in tables_dict]
    extras = sorted(t for t in present if t not in _EXPECTED_TABLE_ORDER)
    return ordered + extras


def _format_tables_section(audit: dict[str, Any]) -> list[str]:
    lines = ["## Table Acceptance Summary", ""]
    tables_raw = audit.get("tables")
    if not isinstance(tables_raw, dict) or not tables_raw:
        lines.extend(["No table counts recorded.", ""])
        return lines

    lines.extend(
        [
            "| Table | Input Rows | Accepted Rows | Rejected / Removed | Acceptance Rate | Rejection Rate |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    total_in = 0
    total_acc = 0
    total_rej = 0

    for table_name in _ordered_tables(tables_raw):
        entry = tables_raw.get(table_name)
        if not isinstance(entry, dict):
            continue
        inp = _safe_int(entry.get("input"))
        acc = _safe_int(entry.get("accepted"))
        rej = _safe_int(entry.get("rejected"))
        total_in += inp
        total_acc += acc
        total_rej += rej
        lines.append(
            f"| {_escape_md_cell(table_name)} | {inp:,} | {acc:,} | {rej:,} "
            f"| {_pct(acc, inp)} | {_pct(rej, inp)} |"
        )

    lines.append(
        f"| **Total** | **{total_in:,}** | **{total_acc:,}** | **{total_rej:,}** "
        f"| **{_pct(total_acc, total_in)}** | **{_pct(total_rej, total_in)}** |"
    )
    lines.append("")
    return lines


def _format_rules_section(audit: dict[str, Any]) -> list[str]:
    lines = ["## Normalization and Validation Rules", ""]
    rules_raw = audit.get("rules")
    if not isinstance(rules_raw, list) or not rules_raw:
        lines.extend(["No rule counts recorded.", ""])
        return lines

    action_totals: dict[str, int] = {action: 0 for action in _ALLOWED_ACTIONS}
    rows_out: list[tuple[str, str, str, int]] = []

    for item in rules_raw:
        if not isinstance(item, dict):
            continue
        table = _escape_md_cell(item.get("table", ""))
        rule = _escape_md_cell(item.get("rule", ""))
        action_raw = str(item.get("action", "")).strip().lower()
        action = action_raw if action_raw in _ALLOWED_ACTIONS else "unknown"
        count = _safe_int(item.get("rows"))
        if action in action_totals:
            action_totals[action] += count
        rows_out.append((table, rule, action, count))

    lines.extend(
        [
            "| Action | Total Rule Applications |",
            "| --- | ---: |",
        ]
    )
    for action in _ALLOWED_ACTIONS:
        lines.append(f"| {action} | {action_totals[action]:,} |")

    lines.extend(
        [
            "",
            "> Note: `transformed` rules can overlap on the same accepted row, so "
            "\"Total Rule Applications\" sums per-rule hits and may exceed total "
            "input rows. `rejected` and `removed` assign one primary reason per "
            "excluded row.",
            "",
            "| Table | Rule | Action | Rows Affected |",
            "| --- | --- | --- | ---: |",
        ]
    )
    for table, rule, action, count in rows_out:
        lines.append(f"| {table} | {rule} | {action} | {count:,} |")

    lines.append("")
    return lines


def _recommendation_for_rule(rule: str) -> str:
    return _RULE_RECOMMENDATIONS.get(
        rule,
        "Inspect aggregate rule frequency and update upstream extract validation "
        "or normalization rules accordingly.",
    )


def _format_recommendations_section(audit: dict[str, Any]) -> list[str]:
    lines = ["## Top Rejection Reasons and Recommendations by Table", ""]
    tables_raw = audit.get("tables") if isinstance(audit.get("tables"), dict) else {}
    rules_raw = audit.get("rules") if isinstance(audit.get("rules"), list) else []

    if not tables_raw and not rules_raw:
        lines.extend(["No table or rule counts available for recommendations.", ""])
        return lines

    reasons_by_table: dict[str, list[tuple[str, str, int]]] = {}
    all_table_keys: dict[str, Any] = dict(tables_raw)

    for item in rules_raw:
        if not isinstance(item, dict):
            continue
        table = str(item.get("table", "")).strip()
        if not table:
            continue
        all_table_keys.setdefault(table, {})
        action = str(item.get("action", "")).strip().lower()
        if action not in _REJECTION_ACTIONS:
            continue
        count = _safe_int(item.get("rows"))
        if count <= 0:
            continue
        rule = str(item.get("rule", "")).strip()
        reasons_by_table.setdefault(table, []).append((rule, action, count))

    for table_name in _ordered_tables(all_table_keys):
        table_entry = tables_raw.get(table_name)
        inp = _safe_int(table_entry.get("input")) if isinstance(table_entry, dict) else 0
        table_rej = (
            _safe_int(table_entry.get("rejected")) if isinstance(table_entry, dict) else 0
        )
        safe_table = _escape_md_cell(table_name)
        lines.append(f"### {safe_table}")
        lines.append("")

        reasons = reasons_by_table.get(table_name, [])
        reasons.sort(key=lambda item: (-item[2], item[0]))
        total_from_rules = sum(item[2] for item in reasons)
        rej_denom = table_rej if table_rej > 0 else total_from_rules

        if not reasons:
            if inp > 0:
                lines.append(
                    f"- **Top rejection/removal reasons:** None (0 rejected/removed out of "
                    f"{inp:,} input rows)."
                )
            else:
                lines.append("- **Top rejection/removal reasons:** None recorded.")
            lines.append("- **Recommendations:**")
            lines.append(
                f"  - No rejection-driven remediation needed for `{safe_table}`; "
                "maintain existing upstream validation and periodic schema checks."
            )
            lines.append("")
            continue

        lines.append("- **Top rejection/removal reasons:**")
        top_reasons = reasons[:_TOP_REASONS_LIMIT]
        for idx, (rule, action, count) in enumerate(top_reasons, start=1):
            safe_rule = _escape_md_cell(rule)
            share_parts = []
            if inp > 0:
                share_parts.append(f"{_pct(count, inp)} of input")
            if rej_denom > 0:
                share_parts.append(f"{_pct(count, rej_denom)} of table rejections")
            share_text = f" ({'; '.join(share_parts)})" if share_parts else ""
            lines.append(
                f"  {idx}. `{safe_rule}` ({action}): {count:,} rows{share_text}"
            )

        remaining = len(reasons) - len(top_reasons)
        if remaining > 0:
            lines.append(
                f"  - Additional lower-frequency reasons recorded: {remaining}."
            )

        lines.append("- **Recommendations:**")
        if inp > 0 and (rej_denom / inp) >= 0.05:
            lines.append(
                f"  - **Priority:** `{safe_table}` excludes {_pct(rej_denom, inp)} "
                f"({rej_denom:,} of {inp:,} input rows); review the leading rule(s) "
                "below before downstream analysis."
            )
        seen_rules: set[str] = set()
        for rule, _action, count in top_reasons:
            if rule in seen_rules:
                continue
            seen_rules.add(rule)
            safe_rule = _escape_md_cell(rule)
            lines.append(
                f"  - `{safe_rule}` ({count:,} rows): {_recommendation_for_rule(rule)}"
            )
        lines.append("")

    return lines


def render_report(audit: dict[str, Any], research: dict[str, Any]) -> str:
    """Render data_quality.md contents from aggregate audit and research dicts."""
    lines = [
        "# Data Quality Report",
        "",
        "This report contains **aggregate metrics only**. No patient-level records, "
        "identifiers, or salts are included.",
        "",
    ]
    lines.extend(_format_research_section(research))
    lines.extend(_format_tables_section(audit))
    lines.extend(_format_rules_section(audit))
    lines.extend(_format_recommendations_section(audit))
    return "\n".join(lines)


def write_report(
    out_dir: str | pathlib.Path,
    audit: dict[str, Any],
    research: dict[str, Any],
) -> None:
    """Write data_quality.md to out_dir using only aggregate audit and research dicts."""
    target_dir = pathlib.Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / "data_quality.md"
    report_path.write_text(render_report(audit, research), encoding="utf-8")
