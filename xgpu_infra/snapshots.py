"""Opt-in root-disk checkpoints for the bundled single-node Hetzner VPS."""
import json
from decimal import Decimal

import httpx
from fastapi import HTTPException
from psycopg.rows import dict_row

from xgpu_infra.vault import Vault

DDL = """
CREATE TABLE vps_snapshots (
 run_id uuid PRIMARY KEY REFERENCES tf_runs(id),
 image_id bigint NOT NULL, disk_gb integer NOT NULL,
 size_gb numeric, created timestamptz NOT NULL DEFAULT now()
);
"""
QUERY = """SELECT s.*,r.status,r.revision,r.pinned
 FROM vps_snapshots s JOIN tf_runs r ON r.id=s.run_id
 WHERE r.project_id=%s AND r.environment=%s AND r.stack=%s
 ORDER BY s.created DESC"""


def scope(row):
    return row["project_id"], row["environment"], row["stack"]


def catalog(ctx, inp):
    pid = ctx.project_id
    name = inp.environment
    with ctx.svc.store.state_connection() as db:
        db.row_factory = dict_row
        env = db.execute("SELECT definition, revision FROM environments WHERE project_id=%s AND name=%s",
                         (pid, name)).fetchone()
        if not env:
            raise HTTPException(404, "Unknown environment")
        definition = json.loads(env["definition"])
        if definition["provider"] != "hetzner":
            raise ValueError("Snapshots require Hetzner")
        rows = db.execute(QUERY, (pid, name, "main")).fetchall()
    rev, profile = Vault(ctx.svc.store).records(pid)[definition["profile"]]
    if profile.provider != "hetzner":
        raise ValueError("Connection changed")
    headers = {"Authorization": "Bearer " + profile.secret("token")}
    with httpx.Client(base_url="https://api.hetzner.cloud/v1/", headers=headers, timeout=10) as client:
        pricing = client.get("pricing").raise_for_status().json()["pricing"]
        rate = Decimal(pricing["image"]["price_per_gb_month"]["net"])
        items = []
        for entry in rows:
            pinned = json.loads(entry["pinned"])
            match = pinned["cloud"] == definition["profile"] and pinned["credential_revision"] == rev
            items.append({
                "id": str(entry["run_id"]), "image": str(entry["image_id"]), "created": entry["created"].isoformat(),
                "size": entry["size_gb"] and str(entry["size_gb"]),
                "monthly": str(rate * entry["size_gb"]) if entry["size_gb"] is not None else None,
                "eligible": match and entry["status"] == "APPLIED" and entry["revision"] == env["revision"],
            })
    return {"items": items, "rate": str(rate.normalize()), "currency": pricing["currency"]}


def policy(db, row, definition, base):  # noqa: C901
    stored = json.loads(row.get("pinned") or "{}")
    choice = stored.get("checkpoint") or row.get("checkpoint")
    if not choice:
        return {}
    if (base["template"] != "hetzner-vps" or definition["nodes"] != 1
            or row["stack"] != "main" or definition["consumer"] != "core"):
        raise ValueError("Only single training VPS environments on Hetzner support snapshots")
    last = db.execute("""SELECT status, intent, revision, hosts FROM tf_runs
        WHERE project_id=%s AND environment=%s AND stack=%s AND id<>%s
        AND status IN ('CONFIGURED','APPLIED','CONFIGURE_FAILED','UNCERTAIN')
        ORDER BY created DESC LIMIT 1""", (*scope(row), row["id"])).fetchone()
    if not last or last["revision"] != row["revision"]:
        raise ValueError("No previous deployment")
    if choice == "save" and row["intent"] == "destroy":
        hosts = json.loads(last["hosts"] or "[]")
        if last["status"] != "CONFIGURED" or len(hosts) != 1:
            raise ValueError("Snapshot requires a configured server")
        return {"checkpoint": choice, "snapshot_host": hosts[0]["external_uid"]}
    if choice not in ("restore", "fast") or row["intent"] != "plan":
        raise ValueError("Invalid snapshot operation")
    if last["intent"] != "destroy" or last["status"] != "APPLIED":
        raise ValueError("Restore requires an empty, successfully destroyed stack")
    source = stored.get("snapshot_run") or row.get("snapshot_run")
    item = next((x for x in db.execute(QUERY, scope(row)).fetchall() if str(x["run_id"]) == source), None)
    if not item or item["status"] != "APPLIED" or item["revision"] != last["revision"]:
        raise ValueError("Snapshot does not match this environment")
    previous = json.loads(item["pinned"])
    if any(base[k] != previous[k] for k in ("cloud", "credential_revision")):
        raise ValueError("Snapshot requires the same connection")
    if choice == "fast" and base["bundle"] != previous["bundle"]:
        raise ValueError("Bootstrap changed. Use a full restore.")
    return {"checkpoint": choice, "snapshot_run": source, "restore_image": str(item["image_id"])}


def record(db, row, data):
    if row["intent"] != "destroy" or json.loads(row["pinned"] or "{}").get("checkpoint") != "save":
        raise HTTPException(409, "Snapshot not authorized")
    db.execute("""INSERT INTO vps_snapshots(run_id, image_id, disk_gb, size_gb)
                  VALUES (%s,%s,%s,%s)""", (row["id"], data["image_id"], data["disk_gb"], data.get("size_gb")))
    return {"saved": True}
