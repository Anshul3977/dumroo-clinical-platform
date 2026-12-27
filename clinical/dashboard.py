"""Run-local dashboard measurements. Only aggregates leave the staging directory."""
import json
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path

import duckdb

from .funnel import visible_counts
from .query_sql import research_count


def collect(db, table, identifiers):
    from .pipeline import NUMBER

    columns = {row[0].lower() for row in db.execute("describe source_rows").fetchall()}
    sensitive = {"patient", "encounter", "payer"}
    if table == "patients":
        sensitive = {"id", "first", "last", "maiden", "address", "ssn", "drivers", "passport"}
    fields = sorted(columns & sensitive)
    for value, in db.execute(f"""
        SELECT DISTINCT trim(v) FROM (
            SELECT unnest([{','.join(fields)}]) v FROM source_rows
        ) WHERE length(trim(v)) >= 4
    """).fetchall():
        identifiers.add(value.encode())

    # Independent projections from trimmed CSVs, before validation and publication.
    queries = {
        "patients": """SELECT id, calendar(birthdate) dob FROM raw_rows WHERE NOT dup
            QUALIFY count(*) OVER (PARTITION BY id)=1
              AND (deathdate IS NULL OR calendar(deathdate) IS NOT NULL)""",
        "medications": """SELECT patient, min(calendar(start)) rx FROM raw_rows
            WHERE coalesce(generic(description), rx_generic(code))='metformin'
            GROUP BY patient""",
        "conditions": """SELECT DISTINCT patient FROM raw_rows
            WHERE code='44054006' AND calendar(start) IS NOT NULL""",
        "observations": f"""SELECT patient, max(calendar(date)) lab FROM
            (SELECT *, try_cast(value AS DOUBLE) n FROM raw_rows
             WHERE code='4548-4' AND regexp_full_match(value,'{NUMBER}'))
            WHERE isfinite(n) AND CASE lower(units)
                WHEN 'mmol/mol' THEN n/10.929+2.15
                WHEN 'percent' THEN n WHEN '%' THEN n END > 5.7 GROUP BY patient"""
    }
    db.execute(f"CREATE TEMP TABLE src_{table} AS " + queries[table])


def units(db, source):
    return [dict(unit=u, rows=n) for u, n in db.execute(f"""
        SELECT CASE WHEN lower(units) IN ('%', 'percent','mmol/mol') THEN lower(units)
                    WHEN units IS NULL THEN 'Missing' ELSE 'Other' END, count(*)
        FROM {source} WHERE code='4548-4' GROUP BY 1 ORDER BY 1
    """).fetchall()]


def measure(db, shift, stats):
    stats["raw"] = db.execute("""
        SELECT count(*) FROM src_patients p JOIN src_medications m ON p.id=m.patient
        JOIN src_conditions c ON c.patient=p.id JOIN src_observations o ON o.patient=p.id
        WHERE lab>rx AND strftime(rx,'%Y%m%d')::BIGINT-strftime(dob,'%Y%m%d')::BIGINT>=180000
    """).fetchone()[0]
    stats["after"] = units(db, "clean.observations")
    stats["adult"], stats["diabetes"] = db.execute("""
        WITH adults AS (SELECT patient_id FROM clean.medications WHERE drug='metformin'
            GROUP BY patient_id HAVING arg_min(age_at_start,start)>=18)
        SELECT count(*), count(*) FILTER (WHERE patient_id IN
            (SELECT patient_id FROM clean.conditions WHERE code='44054006')) FROM adults
    """).fetchone()
    db.execute(f"""CREATE TEMP TABLE offsets AS SELECT pid,
        {'-delta' if shift else 'full_offset(raw_id)'} AS diff FROM identities""")
    for table, date in [('medications','start'), ('observations','date'), ('conditions',None)]:
        replacement = f' REPLACE ("{date}"+diff AS "{date}")' if date else ''
        db.execute(f"""CREATE TEMP TABLE {table} AS SELECT t.*{replacement}
            FROM clean.{table} t JOIN offsets ON patient_id=pid""")
    stats["opposite"] = research_count(db)
    db.execute("DROP TABLE medications; DROP TABLE observations; DROP TABLE conditions")


def completeness(db, table, required, stats):
    from .pipeline import FIELDS, REQUIRED

    optional = set(FIELDS[table].split()) - REQUIRED[table]
    if table == "medications":
        optional -= {"code", "description"}
    fields = sorted(optional)
    expressions = [required] + [f"{field} IS NULL" for field in fields]
    counts = ", ".join(f"count(*) FILTER (WHERE {expr})" for expr in expressions)
    total, missing, *blanks = db.execute(f"SELECT count(*), {counts} FROM raw_rows").fetchone()
    complete = total - missing
    stats.setdefault("required", []).append(dict(
        table=table, rows=total, complete_rows=complete, missing_rows=missing,
        completeness_pct=100*complete/total if total else None))
    for field, n in zip(fields, blanks):
        stats.setdefault("optional", []).append(dict(
            table=table, field=field, rows=total, missing_rows=n,
            missing_pct=100*n/total if total else None))


def changes(db, unit_sql, stats):
    stats["exclusions"] = [dict(reason=r, rows=n) for r, n in db.execute("""
        SELECT reason, count(*) FROM reviewed WHERE code='4548-4' AND reason IS NOT NULL
        GROUP BY reason ORDER BY reason""").fetchall()]
    stats["changes"] = [dict(source_unit=u, target_unit=v, rows=n)
                        for u, v, n in db.execute(f"""
        WITH converted AS (SELECT units, u, {unit_sql} AS target FROM valid)
        SELECT CASE WHEN units IS NULL THEN 'Missing'
                    WHEN target IS NOT NULL OR u IS NULL OR u IN ('ratio','{{nominal}}') THEN units ELSE 'Other' END,
               coalesce(target, 'Missing'), count(*)
        FROM converted WHERE units IS DISTINCT FROM target
        GROUP BY 1,2 ORDER BY 1,2""").fetchall()]


def scan(out, identifiers, build_id):
    from .pipeline import PipelineError

    receipt = out / "scan.json"
    with TemporaryDirectory(dir=out.parent) as tmp:
        # Export scalar values without CSV quoting or escaping, one field per line.
        logical = []
        with duckdb.connect(str(out / "clinical.duckdb"), read_only=True) as db:
            for table, in db.execute("SHOW TABLES").fetchall():
                name = '"' + table.replace('"', '""') + '"'
                path = Path(tmp) / str(len(logical))
                logical.append(path)
                db.execute(f"""COPY (SELECT concat_ws(chr(10), COLUMNS(*)::VARCHAR)
                    FROM {name}) TO ? (FORMAT CSV, HEADER false, QUOTE '', DELIMITER '\n')""",
                           [str(path)])
        files = [*out.iterdir(), receipt]
        result = dict(status="passed", identifiers_checked=len(identifiers),
                      files_checked=len(files), logical_tables_checked=len(logical),
                      identifiers_found=0)
        # Stage the success receipt itself. Nothing is promoted until it passes too.
        receipt.write_text(json.dumps(dict(build_id=build_id, scan=result)))
        paths = files + logical
        compiler = shutil.which("gcc")
        if compiler and identifiers and all(len(i) >= 4 for i in identifiers):
            scanner = Path(tmp) / "scanner"
            subprocess.run([compiler, "-O3", "-fopenmp", Path(__file__).with_name("scan.c"),
                            "-o", scanner], check=True, env={**os.environ, "TMPDIR": tmp})
            patterns = len(identifiers).to_bytes(4, "big") + b"".join(
                len(i).to_bytes(4, "big") + i for i in identifiers)
            failed = subprocess.run([scanner, *paths], input=patterns).returncode != 0
        else:
            patterns = b'\n'.join(i for i in identifiers if b'\n' not in i)
            check = subprocess.run(['grep', '-aF', '-f', '-', '--', *paths], input=patterns,
                                   env={**os.environ, 'LC_ALL':'C'}, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
            failed = check.returncode != 1 or any(
                token in path.read_bytes() for token in identifiers if b'\n' in token for path in paths
            )
        if failed:
            raise PipelineError("Privacy scan failed. No output published.")


def funnel_counts(audit, stats, count):
    return visible_counts([audit['tables']['patients']['accepted'], stats['adult'],
                           stats['diabetes'], count])


def publish(out, audit, stats, identifiers, shift, count, pandas):
    counts = funnel_counts(audit, stats, count)
    withheld = counts[-1] is None

    def safe(n):
        return n if not withheld and n >= 10 else None

    tables = [dict(table=t, **v) for t,v in audit['tables'].items()]
    rules = audit['rules']
    completeness, duplicates, conversions = [], [], []
    reasons = {}
    for r in rules:
        t, rule, n = r['table'], r['rule'], r['rows']
        if rule == 'blank_retained':
            total = audit['tables'][t]['accepted']
            completeness.append(dict(table=t, rows=total, complete_rows=total-n, rows_with_blanks=n,
                                     completeness_pct=100*(total-n)/total if total else None))
        if rule == 'duplicate':
            duplicates.append(dict(table=t, rows=n))
        if rule == 'unit_normalized':
            conversions.append(dict(table=t, rule=rule, rows=n))
        if r['action'] != 'transformed' and n:
            reasons[rule] = reasons.get(rule, 0) + n
    accepted = sum(t['accepted'] for t in tables)
    stages = [
        dict(key='ingest', label='Ingest', rows=sum(t['input'] for t in tables), description='Source CSV rows'),
        dict(key='normalize', label='Normalize', rows=accepted, description='Rows passing validation'),
        dict(key='pseudonymize', label='Pseudonymize', rows=accepted, description='Rows linked by pseudonym'),
        dict(key='query', label='Query', rows=safe(count), suppressed=withheld, description='Patients meeting the HbA1c criterion')]
    funnel = [dict(key=k, label=l, count=n, suppressed=n is None) for n,(k,l) in zip(counts, [
        ('patients','All patients'),
        ('adult_metformin','Age 18+ at first metformin'),
        ('diabetes','Diagnosed with diabetes'),
        ('hba1c','Later HbA1c above 5.7%')])]
    raw = stats['raw']
    match = count == pandas == raw
    verification = dict(duckdb=safe(count), pandas=safe(pandas), raw_sql=safe(raw),
                        match=match, verified=match, suppressed=withheld or min(count,pandas,raw)<10)
    plain, shifted = (stats['opposite'], count) if shift else (count, stats['opposite'])
    privacy = dict(method='HMAC-SHA256', salt_source='runtime',
                   replaced_fields=['Patient ID','Name','Address','Encounter ID'],
                   dropped_fields=['SSN','Drivers license','Passport','Payer'])
    obj = dict(build_id=stats["build_id"], min_count=10, tables=tables, stages=stages, rules=rules,
               rejections=[dict(reason=k, rows=v) for k,v in sorted(reasons.items())],
               quality=dict(required_completeness=stats["required"], optional_missingness=stats["optional"],
                            conversion_breakdown=stats["changes"], completeness=completeness, duplicates=duplicates, unit_conversions=conversions,
                            hba1c_units=dict(exclusions=stats["exclusions"], before=stats['before'], after=stats['after'])),
               research=dict(funnel=funnel, verification=verification), privacy=privacy,
               date_shift=dict(output_shifted=shift, unshifted_count=safe(plain), shifted_count=safe(shifted),
                               match=plain==shifted, suppressed=withheld or min(plain,shifted)<10, available=True))
    path = out / 'dashboard.json'
    path.write_text(json.dumps(obj))
    scan(out, identifiers, stats["build_id"])
