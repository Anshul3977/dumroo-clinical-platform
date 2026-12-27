"""Validate in memory. Only the final projections enter the attached database."""
from functools import lru_cache
import hashlib
import hmac
import json
import re
from pathlib import Path

import duckdb

from . import dashboard
from .query_sql import research_cohort

FIELDS = {
    "patients": "id birthdate deathdate gender first last prefix suffix maiden address city state zip",
    "conditions": "patient encounter start stop code",
    "medications": "patient encounter start stop code description",
    "observations": "patient encounter date code value units",
}
DRUGS = {
    "metformin": ("metformin glucophage riomet fortamet glumetza "
                  "janumet glucovance actoplus synjardy invokamet "
                  "xigduo kombiglyze jentadueto kazano prandimet"),
    "lisinopril": "lisinopril zestril prinivil",
    "atorvastatin": "atorvastatin lipitor",
    "amlodipine": "amlodipine norvasc",
    "insulin glargine": "lantus basaglar toujeo",
    "simvastatin": "simvastatin zocor",
    "losartan": "losartan cozaar",
    "levothyroxine": "levothyroxine synthroid",
    "hydrochlorothiazide": "hydrochlorothiazide microzide",
    "ibuprofen": "ibuprofen advil motrin",
    "acetaminophen": "acetaminophen tylenol paracetamol",
}
# Fixed vocabulary of reviewed clinical labels. Never learn categories during ingestion.
CATEGORIES = {'10480-2': ['Positive (qualifier value)'],
 '20454-5': ['Urine protein test = + (finding)',
             'Urine protein test = ++ (finding)',
             'Urine protein test = +++ (finding)'],
 '21905-5': ['T1 category (finding)',
             'T2 category (finding)',
             'T3 category (finding)',
             'T4 category (finding)'],
 '21906-3': ['N0 category (finding)',
             'N1 category (finding)',
             'N2 category (finding)',
             'N3 category (finding)'],
 '21907-1': ['M0 category (finding)', 'M1 category (finding)'],
 '21908-9': ['Stage 1 (qualifier value)',
             'Stage 1A (qualifier value)',
             'Stage 2 (qualifier value)',
             'Stage 2A (qualifier value)',
             'Stage 2B (qualifier value)',
             'Stage 3 (qualifier value)',
             'Stage 3A (qualifier value)',
             'Stage 3C (qualifier value)',
             'Stage 4 (qualifier value)'],
 '21924-6': ['Negative (qualifier value)'],
 '2514-8': ['Urine ketone test = + (finding)',
            'Urine ketone test = +++ (finding)',
            'Urine ketone test = trace (finding)'],
 '25428-4': ['Urine glucose test = ++ (finding)'],
 '28245-9': ['No signs/symptoms', 'Severe signs/symptoms'],
 '32167-9': ['Cloudy urine (finding)', 'Translucent (qualifier value)'],
 '32465-7': ['Normal size prostate', 'Prostate enlarged on PR'],
 '417181009': ['Negative (qualifier value)'],
 '44667-4': ['None (qualifier value)'],
 '46288-7': ['Surgical biopsy result abnormal', 'Surgical biopsy result normal'],
 '55277-8': ['HIV positive', 'not HIV positive'],
 '5767-9': ['Cloudy urine (finding)',
            'Foul smelling urine (finding)',
            'Urine smell ammoniacal (finding)'],
 '5770-3': ['Finding of bilirubin in urine (finding)'],
 '5778-6': ['Brown color (qualifier value)', 'Reddish color urine'],
 '5794-3': ['Blood in urine (finding)', 'Urine blood test = negative (finding)'],
 '5799-2': ['Urine leukocyte test negative (finding)'],
 '5802-4': ['Urine nitrite negative (finding)'],
 '59557-9': ['Treatment changed (situation)'],
 '63513-6': ['No', 'Yes'],
 '69453-9': ["Alzheimer's disease (disorder)",
             'Bullet wound',
             'Cardiac Arrest',
             'Chronic congestive heart failure (disorder)',
             'Chronic obstructive bronchitis (disorder)',
             'Concussion injury of brain',
             'Death due to acute respiratory failure',
             'Death due to sepsis',
             'Drug overdose',
             'End stage renal disease (disorder)',
             "Familial Alzheimer's disease of early onset (disorder)",
             'Fracture of the vertebral column with spinal cord injury',
             'Malignant neoplasm of breast (disorder)',
             'Malignant tumor of colon',
             'Myocardial Infarction',
             'Neoplasm of prostate',
             'Non-small cell lung cancer (disorder)',
             'Overlapping malignant neoplasm of colon',
             'Pneumonia',
             'Primary malignant neoplasm of colon',
             'Pulmonary emphysema (disorder)',
             'Secondary malignant neoplasm of colon',
             'Small cell carcinoma of lung (disorder)',
             'Stroke',
             'Sudden Cardiac Death'],
 '71802-3': ['Patient is homeless'],
 '72166-2': ['Current every day smoker', 'Former smoker', 'Never smoker'],
 '75325-1': ['Dyspnea (finding)',
             'Dyspnea on exertion (finding)',
             'Edema (finding)',
             'Orthopnea (finding)',
             'Paroxysmal dyspnea (finding)',
             'Rales (finding)'],
 '76690-7': ['bisexual', 'heterosexual'],
 '80271-0': ["Positive Murphy's Sign"],
 '85318-4': ['greater than 2.2', 'less than 1.8'],
 '85319-2': ['Negative (qualifier value)', 'Positive (qualifier value)'],
 '85337-4': ['Negative (qualifier value)', 'Positive (qualifier value)'],
 '85339-0': ['Negative (qualifier value)', 'Positive (qualifier value)'],
 '88020-3': ['Class I', 'Class II', 'Class III', 'Class IV'],
 '88021-1': ['Objective evidence of minimal cardiovascular disease',
             'Objective evidence of moderately severe cardiovascular disease',
             'Objective evidence of severe cardiovascular disease'],
 '88040-1': ['Improving (qualifier value)', 'Worsening (qualifier value)']}

DATE_PATTERN = (r"([0-9]{4}/[0-9]{2}/[0-9]{2}|[0-9]{4}-[0-9]{2}-[0-9]{2}"
                r"(T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]+)?)?"
                r"(Z|[+-]([01][0-9]|2[0-3]):?[0-5][0-9])?)?)")


class PipelineError(ValueError):
    """Only fixed, safe messages may be displayed by the CLI."""


METFORMIN = re.compile(r"\b(?:" + "|".join(DRUGS["metformin"].split()) + r")\b")
NEGATION = re.compile(r"\b(?:non|no|without|not)[\s-]+$")


def generic(description):
    # Repeat until removing formulation details exposes no further aliases.
    while True:
        normalized = _normalize(description)
        if normalized == description:
            return normalized
        description = normalized


def _normalize(description):
    text = " ".join(description.lower().split())
    if any(not NEGATION.search(text[:m.start()]) for m in METFORMIN.finditer(text)):
        return "metformin"
    text = re.sub(r"\[[^\]]*\]", "", text).strip() or text.strip("[]")
    text = text.replace("vitamin b 12", "vitamin b12").replace("hydrocholoride", "hydrochloride")
    names = []
    for part in re.split(r"\s*/(?!\s*(?:ml\b|actuat\b|hr\b|h\b|day\b|g\b|kg\b|[0-9]))\s*", text):
        part = re.sub(r"^(?:(?:nda\d+|abuse-deterrent|\d+(?:\.\d+)?\s*"
                      r"(?:hr|actuat|mcg|mg|g|ml))\s+)+", "", part)
        name = re.split(r"\s+(?:\d|oral\b|tablet\b|capsule\b|injection\b|transdermal\b)", part)[0]
        name = re.sub(r" (?:hydrochloride|modified|macrocrystals)$", "", name)
        name = {"losartan potassium": "losartan", "levothyroxine sodium": "levothyroxine"}.get(name, name)
        for drug, variants in DRUGS.items():
            if name == drug or name in variants.split():
                name = drug
                break
        if name.strip():
            names.append(name.strip())
    return " / ".join(names)


def pseudonym(salt, domain, raw):
    return hmac.new(salt.encode(), (domain + "\0" + raw).encode(),
                    hashlib.sha256).hexdigest()[:32]


def configure(db, salt, shift):
    def token(domain: str, raw: str) -> str:
        return pseudonym(salt, domain, raw)

    def days(raw: str) -> int:
        n = int(token("shift", raw), 16) % 730
        return n - 365 if n < 365 else n - 364

    db.execute("CREATE TABLE categories(category_code VARCHAR, label VARCHAR)")
    db.executemany("INSERT INTO categories VALUES (?, ?)",
                   [(code, label) for code, labels in CATEGORIES.items() for label in labels])
    db.create_function("token", token)
    db.create_function("full_offset", days, return_type="INTEGER")
    db.create_function("days_offset", days if shift else lambda raw: 0, ["VARCHAR"], return_type="INTEGER")
    db.create_function("generic", lru_cache(8192)(generic), ["VARCHAR"], "VARCHAR")
    db.execute(f"""
        CREATE MACRO calendar(s) AS CASE WHEN regexp_full_match(s, '{DATE_PATTERN}')
          AND left(s,4) <> '0000' THEN try_cast(replace(left(s,10), '/', '-') AS DATE) END;
        CREATE TABLE clean.rejected(source_table VARCHAR, row_number BIGINT, reason VARCHAR);
        CREATE TABLE clean.audit("table" VARCHAR, rule VARCHAR, action VARCHAR, "rows" BIGINT);
    """)


REQUIRED = {
    "patients": {"id", "birthdate"},
    "conditions": {"start", "patient", "code"},
    "medications": {"start", "patient"},
    "observations": {"date", "patient", "code", "value"},
}
# RE2 equivalent of Python str.strip().
SPACE = r"[\p{Z}\x09-\x0d\x1c-\x1f\x{85}]"
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"


def stage(db, table, path):
    if not path.is_file():
        raise PipelineError(f"Missing {table}.csv")
    db.execute("""CREATE OR REPLACE VIEW source_rows AS SELECT * FROM read_csv(
        '""" + str(path).replace("'", "''") + """', header=true, all_varchar=true,
        delim=',', quote='"', escape='"', parallel=false)""")
    columns = [r[0] for r in db.execute("DESCRIBE source_rows").fetchall()]
    trimmed, quoted = [], []
    for col in columns:
        q = '"' + col.replace('"', '""') + '"'
        quoted.append(q)
        trimmed.append(fr"""nullif(regexp_replace({q}, '^{SPACE}+|{SPACE}+$', '', 'g'), '') AS {q}""")
    fields = FIELDS[table].split()
    available = {s.lower() for s in columns}
    if REQUIRED[table] - available or (table == "medications" and not {"description", "code"} & available):
        raise PipelineError(f"Missing required columns in {table}.csv")
    selected = [c if c in available else f"NULL::VARCHAR AS {c}" for c in fields]
    blanks = " OR ".join(f"{q} IS NULL" for q in quoted)
    whitespace = " OR ".join(fr"regexp_matches({q}, '^{SPACE}|{SPACE}$')" for q in quoted)
    db.execute(f"""
        CREATE OR REPLACE TABLE raw_rows AS
        WITH trimmed AS (SELECT {','.join(trimmed)}, ({whitespace}) AS _trimmed FROM source_rows),
        numbered AS (SELECT *, row_number() OVER () AS _rn FROM trimmed)
        SELECT {",".join(selected)},
          ({blanks}) AS _blank, _trimmed, _rn, _rn <> min(_rn) OVER (PARTITION BY {",".join(quoted)}) AS dup
        FROM numbered
    """)


def process(db, table, path, audit, shift, stats, identifiers):
    stage(db, table, path)
    if stats is not None:
        dashboard.collect(db, table, identifiers)
        if table == "observations":
            stats["before"] = dashboard.units(db, "raw_rows")
    patients = table == "patients"
    labs = table == "observations"
    meds = table == "medications"
    dates = ["birthdate", "deathdate"] if patients else ["date"] if labs else ["start", "stop"]
    required = "id IS NULL OR birthdate IS NULL" if patients else (
        f"patient IS NULL OR {dates[0]} IS NULL OR " +
        ("(code IS NULL AND description IS NULL)" if meds else "code IS NULL"))
    if labs:
        required += " OR value IS NULL"
    if stats is not None:
        dashboard.completeness(db, table, required, stats)
    checks = {
        "duplicate": "dup",
        "missing_required_field": required,
        "invalid_date": " OR ".join(f"({d} IS NOT NULL AND d_{d} IS NULL)" for d in dates if d != "stop"),
        **({"conflicting_patient_id": "conflict"} if patients else {"unknown_patient": "pid IS NULL"}),
    }
    extras = [f"calendar({d}) AS d_{d}" for d in dates]
    join = ""
    if patients:
        extras.append("count(*) FILTER (WHERE NOT dup) OVER (PARTITION BY id)>1 AS conflict")
    else:
        join = "LEFT JOIN identities ON patient=raw_id"
    if labs:
        join += " LEFT JOIN categories ON code=category_code AND value=label"
        extras.extend([f"CASE WHEN regexp_full_match(value, '{NUMBER}') THEN try_cast(value AS DOUBLE) END AS num",
                       "nullif(lower(units),'null') AS u"])
        checks.update({
            "non_numeric_observation": "(num IS NULL AND label IS NULL) OR NOT isfinite(num)",
            "invalid_hba1c_value": "code='4548-4' AND num<=0",
            "invalid_hba1c_unit": "code='4548-4' AND coalesce(u,'') NOT IN ('%','percent','mmol/mol')",
            "unsupported_unit": f"num IS NOT NULL AND ({UNIT_SQL}) IS NULL AND (code IN ({KNOWN}) OR u IS NOT NULL)",
            "conversion_overflow": f"NOT isfinite({VALUE_SQL})",
        })
    cases = " ".join(f"WHEN {expr} THEN '{rule}'" for rule, expr in checks.items())
    db.execute(f"""
        CREATE OR REPLACE TABLE reviewed AS
        WITH parsed AS (SELECT *, {','.join(extras)} FROM raw_rows {join})
        SELECT *, CASE {cases} END AS reason FROM parsed;
        DROP TABLE raw_rows;
        INSERT INTO clean.rejected SELECT '{table}', _rn, reason FROM reviewed WHERE reason IS NOT NULL;
        CREATE OR REPLACE VIEW valid AS SELECT * FROM reviewed WHERE reason IS NULL;
    """)
    transforms = {
        "blank_retained": "_blank",
        "whitespace_trimmed": "_trimmed",
        "date_normalized": " OR ".join(f"{d}<>cast(d_{d} AS VARCHAR)" for d in dates),
        "date_shifted": str(shift),
        "patient_pseudonymized": "true",
    }
    if not labs and not patients:
        transforms["invalid_stop_cleared"] = "stop IS NOT NULL AND d_stop IS NULL"
        transforms["stop_before_start"] = "d_stop < d_start"
    if patients:
        transforms["death_before_birth"] = "d_deathdate < d_birthdate"
        db.execute("""
            CREATE TABLE identities AS SELECT id raw_id, token('patient',id) pid,
                days_offset(id) delta, d_birthdate dob FROM valid
        """)
        projection = """
            pid patient_id, dob+delta birthdate, d_deathdate+delta deathdate,
            CASE WHEN upper(gender) IN ('M','F','X','U') THEN upper(gender) END AS gender,
            token('name', cast([prefix,first,last,suffix,maiden] AS JSON)) name_pseudonym,
            token('address', cast([address,city,state,zip] AS JSON)) address_pseudonym
            FROM valid JOIN identities ON id=raw_id"""
    else:
        transforms["encounter_pseudonymized"] = "encounter IS NOT NULL"
        projection = "pid patient_id, token('encounter', encounter) encounter_id, "
        if not labs:
            projection += 'd_start+delta AS "start", d_stop+delta AS "stop", code AS code, '
        if meds:
            transforms["drug_normalized"] = (
                "description IS DISTINCT FROM generic(description) OR (description IS NULL AND code='860975')"
            )
            transforms["metformin_code_conflict"] = "code='860975' AND generic(description)<>'metformin'"
            projection += """
                CASE WHEN description IS NULL AND code='860975' THEN 'metformin'
                     ELSE generic(description) END drug,
                (year(d_start)-year(dob)-(strftime(d_start,'%m%d')<strftime(dob,'%m%d'))::INT)::INT
                 age_at_start FROM valid"""
        elif labs:
            projection += LAB_SQL
        else:
            projection += "CASE WHEN code='44054006' THEN 'Diabetes' END AS description FROM valid"
    db.execute(f"CREATE TABLE clean.{table} AS SELECT {projection}")
    if shift:
        outside = " OR ".join(f'year("{d}") NOT BETWEEN 1 AND 9999' for d in dates)
        if db.execute(f"SELECT EXISTS(SELECT 1 FROM clean.{table} WHERE {outside})").fetchone()[0]:
            raise PipelineError("Shifted date outside years 0001–9999. No output published.")
    if labs:
        if stats is not None:
            dashboard.changes(db, UNIT_SQL, stats)
        transforms["suspected_globulin_mislabel"] = GLOBULIN
        transforms["suspected_protein_mislabel"] = PROTEIN
        transforms["category_retained"] = "label IS NOT NULL"
        transforms["unit_normalized"] = "units IS DISTINCT FROM (" + UNIT_SQL + ")"
    counts = dict(db.execute("SELECT reason,count(*) FROM reviewed GROUP BY reason").fetchall())
    accepted = counts.get(None, 0)
    total = sum(counts.values())
    audit["tables"][table] = dict(input=total, accepted=accepted, rejected=total-accepted)
    sums = ",".join(f"count(*) FILTER (WHERE {expr})" for expr in transforms.values())
    changed = db.execute(f"SELECT {sums} FROM valid").fetchone()
    for rule, rows in [(r, counts.get(r, 0)) for r in checks] + list(zip(transforms, changed)):
        action = "transformed" if rule in transforms else "removed" if rule == "duplicate" else "rejected"
        audit["rules"].append(dict(table=table, rule=rule, action=action, rows=rows))
        db.execute("INSERT INTO clean.audit VALUES (?,?,?,?)", [table, rule, action, rows])
    db.execute("DROP VIEW valid; DROP TABLE reviewed")


GLUCOSE = "code IN ('2339-0','2345-7','1558-6')"
KNOWN = "'33914-3','1742-6','6768-6','1920-8','10834-0','2885-2','4548-4','2339-0','2345-7','1558-6','29463-7','8310-5'"
GLOBULIN = "code='10834-0' AND u='g/l' AND num>0 AND num<10"
PROTEIN = "code='2885-2' AND u='g/dl' AND num>20"
UNIT_SQL = f"""
CASE WHEN label IS NOT NULL THEN NULL
 WHEN code='33914-3' AND u IN ('ml/min','ml/min/{{1.73_m2}}') THEN 'mL/min/{{1.73_m2}}'
 WHEN code IN ('1742-6','6768-6','1920-8') AND u IN ('u/l','[iu]/l') THEN 'U/L'
 WHEN code IN ('10834-0','2885-2') AND u IN ('g/dl','g/l') THEN 'g/dL'
 WHEN code='4548-4' THEN '%'
 WHEN {GLUCOSE} AND u IN ('mmol/l','mg/dl') THEN 'mg/dL'
 WHEN code='29463-7' AND u IN ('lb','lbs','[lb_av]','kg','g') THEN 'kg'
 WHEN code='8310-5' AND u IN ('f','°f','[degf]','c','°c','cel') THEN 'C'
 WHEN code IN ({KNOWN}) THEN NULL
 WHEN u IN ('{{score}}','kg/m2','pg/ml','mg/g','ku/l','ng/dl','m[iu]/l','10*6/ul','u/l','ug/l',
            '{{#}}','[iu]/l','/min','a','ratio','mg/dl','ml/min','ml/min/{{1.73_m2}}','pg','cm',
            'kg','fl','mm[hg]','%','{{t-score}}','cel','ug/dl','g/l','ph','k/ul','units','mmol/l',
            '10*3/ul','g/dl','{{nominal}}','mm','ng/ml','{{count}}','mmhg','mg/l','g','mg','l','ml')
 THEN units END"""
VALUE_SQL = f"""
CASE WHEN {GLOBULIN} THEN num
 WHEN (code IN ('10834-0','2885-2') AND u='g/l') OR ({PROTEIN}) THEN num/10
 WHEN code='29463-7' AND u='g' THEN num/1000
 WHEN code='4548-4' AND u='mmol/mol' THEN num/10.929+2.15
 WHEN {GLUCOSE} AND u='mmol/l' THEN num*18.0182
 WHEN code='29463-7' AND u IN ('lb','lbs','[lb_av]') THEN num*0.45359237
 WHEN code='8310-5' AND u IN ('f','°f','[degf]') THEN (num-32)*5/9
 ELSE num END"""
LAB_SQL = f"""
d_date+delta AS "date", code AS code,
coalesce(label, cast({VALUE_SQL} AS VARCHAR)) AS "value", {UNIT_SQL} AS units FROM valid"""


def build(data, out, salt, shift=False):
    audit, cohort = _build(data, out, salt, shift)
    return audit, len(cohort)


def validate_output(out, salt):
    if not salt or not salt.strip():
        raise PipelineError("Nonblank salt required")
    if out.is_symlink():
        raise PipelineError("Output directory must not be a symbolic link")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise PipelineError("Use an empty output directory")


def _build(data, out, salt, shift, stats=None, identifiers=None):
    validate_output(out, salt)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    out.chmod(0o700)
    audit = {"tables": {}, "rules": []}
    target = out / "clinical.duckdb"
    with duckdb.connect(config={"threads": 4, "temp_directory": ""}) as db:
        db.execute("ATTACH '" + str(target).replace("'", "''") + "' AS clean")
        configure(db, salt, shift)
        for table in FIELDS:
            process(db, table, data / f"{table}.csv", audit, shift, stats, identifiers)
        if stats is not None:
            stats["build_id"] = db.execute("SELECT uuid()::VARCHAR").fetchone()[0]
            db.execute("CREATE TABLE clean.dashboard_build AS SELECT ? AS build_id", [stats["build_id"]])
            dashboard.measure(db, shift, stats)
        for table in [*FIELDS, "rejected"]:
            db.table("clean." + table).write_csv(str(out / f"{table}.csv"), header=True)
        db.execute("USE clean")
        cohort = research_cohort(db)
    (out / "audit.json").write_text(json.dumps(audit, indent=2))
    return audit, cohort


def run(data, out, salt, shift=False):
    data, out = Path(data), Path(out)
    validate_output(out, salt)
    from .crosscheck import cohort_from_raw
    from .report import write_report
    from tempfile import TemporaryDirectory

    if not (data / "patients.csv").exists():
        data /= "coherent-clinical-data-csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        stage_dir = Path(tmp)
        stats, identifiers = {}, {salt.encode()}
        audit, cohort = _build(data, stage_dir, salt, shift, stats, identifiers)
        independent = {pseudonym(salt, "patient", raw) for raw in cohort_from_raw(data)}
        if cohort != independent:
            raise ArithmeticError("Cross-check failed")
        sql, pandas = len(cohort), len(independent)
        suppressed = min(sql, pandas) < 10
        research = dict(duckdb_count=None if suppressed else sql,
                        pandas_count=None if suppressed else pandas,
                        match=sql == pandas, suppressed=suppressed)
        (stage_dir / "research.json").write_text(json.dumps(research, indent=2))
        write_report(stage_dir, audit, research)
        dashboard.publish(stage_dir, audit, stats, identifiers, shift, sql, pandas)
        for artifact in stage_dir.iterdir():
            artifact.chmod(0o600)
        stage_dir.replace(out)
    return research
