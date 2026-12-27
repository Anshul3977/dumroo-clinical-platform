COHORT_SQL = """
WITH first_rx AS (
    SELECT patient_id, min(start) AS first_day, arg_min(age_at_start, start) AS age
    FROM medications WHERE drug = 'metformin' GROUP BY patient_id
)
SELECT f.patient_id FROM first_rx f
WHERE age >= 18
AND EXISTS (SELECT 1 FROM conditions c
            WHERE c.patient_id=f.patient_id AND c.code='44054006')
AND EXISTS (SELECT 1 FROM observations o
            WHERE o.patient_id=f.patient_id AND o.code='4548-4'
              AND o.date > f.first_day AND try_cast(o.value AS DOUBLE) > 5.7)
"""


RESEARCH_SQL = f"SELECT count(*) FROM ({COHORT_SQL})"


def research_cohort(connection):
    return {row[0] for row in connection.execute(COHORT_SQL).fetchall()}


def research_count(connection):
    return connection.execute(RESEARCH_SQL).fetchone()[0]
