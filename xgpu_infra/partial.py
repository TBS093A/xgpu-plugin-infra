"""Plan removal of a persisted partial apply without releasing its uncertainty guard."""

from fastapi import HTTPException

# No timeouts, missing write receipts, rescued states, manual restores or forced unlocks.
# The same predicate drives Overview, plan creation and approval.
ELIGIBLE = """
SELECT r.id, r.template, v.serial
FROM tf_runs r JOIN tf_stacks s USING (project_id, environment, stack)
JOIN LATERAL (SELECT serial,created,fence,restored_from FROM tf_versions
              WHERE stack_id=s.id ORDER BY serial DESC LIMIT 1) v ON true
JOIN tf_locks receipt ON receipt.fence=v.fence AND receipt.stack_id=s.id
WHERE r.project_id=%s AND r.environment=%s AND r.stack=%s
AND r.status='UNCERTAIN' AND r.template IS NOT NULL AND r.rescue IS NULL
AND r.events LIKE '%% > APPLY_FAILED' AND v.restored_from IS NULL
AND receipt.acquired >= r.created AND receipt.released <= r.updated
AND receipt.recovery IS NULL AND v.created BETWEEN r.created AND r.updated
AND NOT EXISTS (SELECT 1 FROM tf_locks WHERE stack_id=s.id AND released IS NULL)
"""


def candidate(db, scope, *, lock=False):
    row = db.execute(ELIGIBLE + (" FOR UPDATE OF r,s" if lock else ""), scope).fetchone()
    if row:
        return {"run": str(row["id"]), "serial": str(row["serial"]), "template": row["template"]}
    return None


def verify(db, row, expected):
    scope = (row["project_id"], row["environment"], row["stack"])
    if (row["intent"] != "destroy" or row.get("checkpoint") or not row.get("template")
            or candidate(db, scope, lock=True) != expected or row["template"] != expected["template"]):
        raise HTTPException(409, "Partial state changed or requires operator reconciliation")
    if db.execute("""SELECT 1 FROM tf_runs WHERE project_id=%s AND environment=%s AND stack=%s
                     AND status IN ('REMOVAL_QUEUED','REMOVAL_PLANNING')""", scope).fetchone():
        raise HTTPException(409, "Removal plan in progress")
