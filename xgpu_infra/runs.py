"""Project-scoped queue for reviewed Git sources and immutable Terraform plans."""

import base64
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, Request
from psycopg.rows import dict_row

from xgpu_infra.catalog import CatalogError
from xgpu_infra.tfhttp import issue
from xgpu_infra.tfstate import LIMIT, Backend, identity
from xgpu_infra.vault import Vault

DDL = """
CREATE TABLE tf_runs (
 id uuid PRIMARY KEY, project_id integer NOT NULL, environment text NOT NULL, stack text NOT NULL,
 revision integer NOT NULL, repo text NOT NULL, branch text NOT NULL, directory text NOT NULL,
 intent text NOT NULL, status text NOT NULL, sha text, digest text, object_key text, preview text,
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now(),
 rescue bytea, expires timestamptz, lease uuid, policy text NOT NULL, events text NOT NULL DEFAULT 'QUEUED',
 FOREIGN KEY(project_id,environment) REFERENCES environments(project_id,name)
);
CREATE UNIQUE INDEX tf_one_run ON tf_runs(project_id,environment,stack)
 WHERE status IN ('QUEUED','PLANNING','APPROVED','APPLYING','UNCERTAIN');
CREATE INDEX tf_history ON tf_runs(project_id,created DESC);
"""
OPS = {"infra.tf_plan", "infra.tf_approve", "infra.tf_runs"}


def source(row):
    policies = json.loads(Path(os.environ["XGPU_TF_SOURCES"]).read_text())
    for item in policies:
        if all(
            item[k] == row[k]
            for k in (
                "project_id",
                "repo",
                "branch",
                "directory",
                "environment",
                "stack",
            )
        ):
            return item
    raise HTTPException(403, "Source not enabled for this project and stack")


def fingerprint(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def validate(row):
    identity(row["project_id"], row["environment"], row["stack"])
    if (
        not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[\w./-]+", row["repo"])
        or not re.fullmatch(r"[a-zA-Z0-9][\w./-]{0,127}", row["branch"])
        or not re.fullmatch(r"\.|[\w-]+(?:/[\w-]+)*", row["directory"])
        or ".." in row["repo"] + row["branch"]
        or row["intent"] not in ("plan", "destroy", "drift")
    ):
        raise HTTPException(422, "Invalid Terraform source or intent")


def operation(store, op, pid, data):
    if not os.getenv("XGPU_TF_SOURCES"):
        raise HTTPException(503, "Terraform runner disabled")
    with store.state_connection() as db:
        db.row_factory = dict_row
        if op == "infra.tf_runs":
            rows = db.execute(
                """SELECT id,environment,stack,repo,branch,directory,intent,sha,preview,digest,created,expires,events,
                CASE WHEN status='REVIEW' AND expires<=now() THEN 'EXPIRED' ELSE status END AS status
                FROM tf_runs WHERE project_id=%s ORDER BY created DESC LIMIT 100""",
                (pid,),
            ).fetchall()
            return {"items": rows}
        if op == "infra.tf_plan":
            row = {
                k: str(data[k])
                for k in (
                    "environment",
                    "stack",
                    "repo",
                    "branch",
                    "directory",
                    "intent",
                )
            }
            row.update(project_id=pid, id=uuid4())
            validate(row)
            row["policy"] = fingerprint(source(row))
            result = db.execute(
                """INSERT INTO tf_runs(id,project_id,environment,stack,revision,repo,branch,directory,intent,status,policy)
                SELECT %(id)s,project_id,name,%(stack)s,revision,%(repo)s,%(branch)s,%(directory)s,%(intent)s,'QUEUED',%(policy)s
                FROM environments WHERE project_id=%(project_id)s AND name=%(environment)s
                ON CONFLICT DO NOTHING RETURNING id""",
                row,
            ).fetchone()
            if result:
                db.execute(
                    """UPDATE tf_runs SET status='SUPERSEDED' WHERE project_id=%(project_id)s
                     AND environment=%(environment)s AND stack=%(stack)s AND status='REVIEW'""",
                    row,
                )
        elif op == "infra.tf_approve":
            result = db.execute(
                """UPDATE tf_runs r SET status='APPROVED',updated=now(),events=events||' > APPROVED'
                FROM environments e WHERE e.project_id=r.project_id AND e.name=r.environment AND e.revision=r.revision
                AND r.project_id=%s AND r.id=%s AND r.digest=%s AND r.status='REVIEW' AND r.expires>now()
                AND r.intent=%s AND r.intent IN ('plan','destroy') RETURNING r.id""",
                (pid, UUID(data["id"]), data["digest"], data["intent"]),
            ).fetchone()
        else:
            raise HTTPException(404)
        if not result:
            raise HTTPException(409, "Unknown environment, busy stack or stale plan")
        return result


def credentials(store, row, policy, definition):
    if not policy.get("cloud"):
        return {}
    name = definition["profile"]
    rev, profile = Vault(store).records(row["project_id"])[name]
    if (
        policy["cloud"] != name
        or rev != policy["credential_revision"]
        or profile.provider != definition["provider"]
    ):
        raise ValueError("Cloud profile changed")
    if profile.provider == "hetzner":
        return {"HCLOUD_TOKEN": profile.secret("token")}
    if profile.provider == "aws":
        return {
            "AWS_REGION": definition["location"],
            **{
                "AWS_" + k.upper(): profile.secret(k)
                for k in ("access_key_id", "secret_access_key", "session_token")
                if k in profile.credentials
            },
        }
    raise ValueError("Unsupported profile")


def transition(db, row, status, phase):
    db.execute(
        """UPDATE tf_runs SET status=%s, updated=now(),events=events||' > '||%s::text WHERE id=%s""",
        (status, phase, row["id"]),
    )


def claim(store, backend):
    with store.state_connection() as db:
        db.row_factory = dict_row
        db.execute("""UPDATE tf_runs SET status=CASE WHEN status='APPLYING' THEN 'UNCERTAIN' ELSE 'FAILED' END,
            events=events||' > TIMEOUT' WHERE status IN ('APPLYING','PLANNING') AND updated<now()-interval '25 minutes'""")
        row = db.execute("""SELECT r.*,e.definition,e.revision AS current_rev,r.expires<=now() AS expired
            FROM tf_runs r JOIN environments e ON e.project_id=r.project_id AND e.name=r.environment
            WHERE status IN ('QUEUED','APPROVED') ORDER BY r.updated LIMIT 1 FOR UPDATE OF r SKIP LOCKED""").fetchone()
        if not row:
            return {}
        apply = row["status"] == "APPROVED"
        scope = (row["project_id"], row["environment"], row["stack"])
        try:
            policy = source(row)
            if (
                row["expired"]
                or row["revision"] != row["current_rev"]
                or fingerprint(policy) != row["policy"]
            ):
                raise ValueError("Stale")
            definition = json.loads(row["definition"])
            env = credentials(store, row, policy, definition)
            if apply:
                raw = backend.objects.get("plans/" + str(row["id"]), row)
        except (
            ValueError,
            KeyError,
            HTTPException,
            OSError,
            CatalogError,
            InvalidTag,
            ClientError,
            BotoCoreError,
        ):
            transition(db, row, "FAILED", "PREFLIGHT_FAILED")
            return {}
        runner, password = issue(backend.signing, scope, ttl=1500, readonly=not apply)
        address = "http://xgpu-plugin-infra:8000/terraform/" + "/".join(map(str, scope))
        env.update(
            {
                "TF_HTTP_" + k: address
                for k in ("ADDRESS", "LOCK_ADDRESS", "UNLOCK_ADDRESS")
            }
        )
        env.update(
            TF_HTTP_USERNAME=runner,
            TF_HTTP_PASSWORD=password,
            TF_VAR_xgpu_environment=json.dumps(definition),
        )
        lease = uuid4()
        status = "APPLYING" if apply else "PLANNING"
        transition(db, row, status, status)
        db.execute("UPDATE tf_runs SET lease=%s WHERE id=%s", (lease, row["id"]))
        return {
            **{
                k: row[k]
                for k in (
                    "id",
                    "repo",
                    "branch",
                    "directory",
                    "intent",
                    "sha",
                    "digest",
                )
            },
            "env": env,
            "lease": lease,
            "plan": base64.b64encode(raw).decode() if apply else None,
            "token": policy.get("token"),
        }


def finish(store, backend, data):
    with store.state_connection() as db:
        db.row_factory = dict_row
        row = db.execute(
            """SELECT * FROM tf_runs WHERE id=%s AND lease=%s AND status IN ('PLANNING','APPLYING')
            FOR UPDATE""",
            (UUID(data["id"]), UUID(data["lease"])),
        ).fetchone()
        if not row:
            raise HTTPException(409)
        phase = data["phase"]
        if phase not in (
            "CHECKOUT",
            "INIT",
            "VALIDATE",
            "PLAN",
            "SHOW",
            "APPLY",
            "DONE",
        ):
            raise HTTPException(400)
        applying = row["status"] == "APPLYING"
        if phase != "DONE":
            status = "UNCERTAIN" if applying and phase == "APPLY" else "FAILED"
            if status == "UNCERTAIN" and data.get("rescue"):
                raw = base64.b64decode(data["rescue"], validate=True)
                if len(raw) <= LIMIT:
                    nonce = os.urandom(12)
                    encrypted = nonce + backend.objects.cipher.encrypt(
                        nonce, raw, row["id"].bytes
                    )
                    db.execute(
                        "UPDATE tf_runs SET rescue=%s WHERE id=%s",
                        (encrypted, row["id"]),
                    )
                    phase += "_RESCUE_SAVED"
            transition(db, row, status, phase + "_FAILED")
            return {}
        if applying:
            transition(db, row, "APPLIED", "INIT > VALIDATE > APPLIED")
            return {}
        sha = data["sha"]
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise HTTPException(400)
        status = "NO_CHANGES"
        digest = key = None
        if data["changes"]:
            if row["intent"] == "drift":
                status = "DRIFT"
            else:
                status = "REVIEW"
                raw = base64.b64decode(data["plan"], validate=True)
                if not 0 < len(raw) <= LIMIT:
                    raise HTTPException(413)
                digest = hashlib.sha256(raw).hexdigest()
                key = backend.objects.put("plans/" + str(row["id"]), raw)
        db.execute(
            """UPDATE tf_runs SET sha=%s,digest=%s,object_key=%s,preview=%s,
            expires=now()+interval '30 minutes' WHERE id=%s""",
            (sha, digest, key, data["preview"][:4000], row["id"]),
        )
        transition(db, row, status, "INIT > VALIDATE > PLAN > " + status)
        return {}


def install(app, store):
    if not os.getenv("XGPU_TF_SOURCES"):
        return
    backend = Backend(store.state_connection, os.environ["XGPU_TF_CONFIG_FILE"])
    secret = Path(os.environ["XGPU_TF_WORKER_KEY"]).read_text().strip()
    if len(secret) < 48:
        raise ValueError("Invalid worker key")

    @app.post("/internal/terraform/{action}", include_in_schema=False)
    def dispatch(action: str, request: Request, data: dict):
        if not hmac.compare_digest(
            request.headers.get("authorization", "").encode(),
            ("Bearer " + secret).encode(),
        ):
            raise HTTPException(403)
        if action == "claim":
            return claim(store, backend)
        if action == "finish":
            return finish(store, backend, data)
        raise HTTPException(404)
