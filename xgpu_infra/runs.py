"""Project-scoped queue of provisioning runs: immutable Terraform plans, then host configuration.

A run builds one stack of an environment from one of two sources:

- a **template** shipped with the plugin (``templates/``), pinned by the digest of the whole bundle;
- a reviewed **Git** source, enabled per project and stack in ``XGPU_TF_SOURCES``.

``plan``/``destroy`` runs stop at REVIEW until approved, ``drift`` is read only, ``configure`` re-runs
the host stages of a template stack without touching Terraform resources. An approved template apply
reports its outputs (``/outputs``): the plugin checks them, takes the hosts into the inventory and
answers with the stages (Ansible, then Kubespray) the runner runs next. The runner streams its
redacted output (``/log``), which is also the run's heartbeat.
"""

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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from pydantic import ValidationError

from xgpu_infra import cluster as cluster_ops
from xgpu_infra import (
    designer,
    enrollment,
    partial,
    provisioned,
    resource_graph,
    runner_settings,
    snapshots,
    templates,
    workloads,
)
from xgpu_infra.catalog import CatalogError
from xgpu_infra.domain import AllocationConflict
from xgpu_infra.kubespray import PreflightError
from xgpu_infra.ports import CoreApiError, CoreSyncUnavailableError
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
# Template sources, host configuration and the live log
TEMPLATE_DDL = """
ALTER TABLE tf_runs ALTER COLUMN repo DROP NOT NULL, ALTER COLUMN branch DROP NOT NULL,
 ALTER COLUMN directory DROP NOT NULL, ADD COLUMN template text, ADD COLUMN pinned text, ADD COLUMN hosts text,
 ADD CONSTRAINT tf_run_source CHECK ((template IS NULL) <> (repo IS NULL));
DROP INDEX tf_one_run;
CREATE UNIQUE INDEX tf_one_run ON tf_runs(project_id,environment,stack)
 WHERE status IN ('QUEUED','PLANNING','APPROVED','APPLYING','CONFIGURING','UNCERTAIN');
CREATE TABLE tf_run_logs (
 seq bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES tf_runs(id) ON DELETE CASCADE,
 stage text NOT NULL, line text NOT NULL, at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tf_run_log_order ON tf_run_logs(run_id, seq);
CREATE TABLE environment_keys (
 project_id integer NOT NULL, environment text NOT NULL, public_key text NOT NULL, private_key bytea NOT NULL,
 created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(project_id, environment),
 FOREIGN KEY(project_id, environment) REFERENCES environments(project_id, name) ON DELETE CASCADE
);
"""
OPS = {"infra.tf_plan", "infra.tf_approve", "infra.tf_runs", "infra.tf_run_log"}
MAINTENANCE = cluster_ops.MAINTENANCE
HOST_ACTIONS = ("configure", *MAINTENANCE)
INTENTS = ("plan", "destroy", "drift", *HOST_ACTIONS)
RUNNING = ("REMOVAL_PLANNING", "PLANNING", "APPLYING", "CONFIGURING")
PHASES = ("CHECKOUT", "INIT", "VALIDATE", "PLAN", "SHOW", "SNAPSHOT", "APPLY", "OUTPUTS", "ANSIBLE", "AGENT", "KUBESPRAY", "DONE")
HOST_PHASES = ("OUTPUTS", "ANSIBLE", "AGENT", "KUBESPRAY")
_LOG_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*|((?i:token|password|secret|authorization)\s*[=:]\s*)\S+"
)


def enabled():
    return bool(os.getenv("XGPU_TF_WORKER_KEY"))


# --- sources -------------------------------------------------------------------------------------


def source(row):
    """The trusted Git source of this project and stack (``XGPU_TF_SOURCES``)."""
    path = os.getenv("XGPU_TF_SOURCES")
    if path:
        for item in json.loads(Path(path).read_text()):
            if all(item[k] == row[k] for k in ("project_id", "repo", "branch", "directory", "environment", "stack")):
                return item
    raise HTTPException(403, "Source not enabled for this project and stack")


def template_policy(store, db, row, definition):
    """What a template run is pinned to: the bundle, the template, the credentials and the stage plan."""
    template = templates.for_environment(definition, row["template"])
    if row.get("intent") == "plan":
        templates.validate_bootstrap(definition)
    revision = Vault(store).records(row["project_id"])[definition["profile"]][0]
    policy = {
        "template": template.id,
        "bundle": templates.bundle_digest(),
        "cloud": definition["profile"],
        "credential_revision": revision,
        "stages": list(template.stages),
        "ssh_user": template.ssh_user,
    }
    if "kubespray" in template.stages:
        release = {"version": runner_settings.kubespray_version(db, row["project_id"]),
                   "repository": templates.kubespray_versions()["repository"]}
    if row.get("intent") in MAINTENANCE:
        if "kubespray" not in template.stages:
            raise ValueError("Maintenance requires a Kubespray cluster")
        policy.update(cluster_ops.policy(store, row, release))
        return policy
    if "kubespray" in template.stages and row.get("intent") in ("plan", "configure"):
        provisioned.check_allocations(store, definition)
    if enrollment.required(definition) and row.get("intent") not in ("destroy", "drift"):
        if "kubespray" in template.stages:
            policy["workload_image"] = enrollment.workload_image()
        policy["agent"] = enrollment.endpoints(db, row["project_id"])
        if row["intent"] == "configure":
            enrollment.require_route(policy)
    policy["workloads"] = workloads.resolve(definition, policy.get("agent", {}).get("collector"))
    if definition.get("design"):
        policy["resource_graph"] = resource_graph.build(definition, policy["workloads"])
    if "kubespray" in template.stages:
        policy["kubespray"] = release
    recovery = row.get("recovery") or json.loads(row.get("pinned") or "{}").get("recovery")
    if recovery:
        policy["recovery"] = recovery
    policy.update(snapshots.policy(db, row, definition, policy))
    return policy


def policy_of(store, db, row, definition):
    return template_policy(store, db, row, definition) if row["template"] is not None else source(row)


def fingerprint(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def validate(row):
    identity(row["project_id"], row["environment"], row["stack"])
    if row["intent"] not in INTENTS:
        raise HTTPException(422, "Invalid Terraform source or intent")
    if row.get("template") is not None:
        if row["template"] and row["template"] not in templates.catalog():
            raise HTTPException(422, "Unknown template")
        return
    if (
        row["intent"] in HOST_ACTIONS
        or not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[\w./-]+", row["repo"])
        or not re.fullmatch(r"[a-zA-Z0-9][\w./-]{0,127}", row["branch"])
        or not re.fullmatch(r"\.|[\w-]+(?:/[\w-]+)*", row["directory"])
        or ".." in row["repo"] + row["branch"]
    ):
        raise HTTPException(422, "Invalid Terraform source or intent")


# --- operations ----------------------------------------------------------------------------------


def queue_run(store, db, pid, data, *, request=None):
    row = {k: str(data.get(k) or default) for k, default in (("environment", ""), ("stack", "main"), ("intent", "plan"))}
    if data.get("repo"):
        row.update({k: str(data.get(k) or default) for k, default in (("repo", ""), ("branch", "main"), ("directory", "."))})
        row["template"] = None
    else:
        row.update(repo=None, branch=None, directory=None, template=str(data.get("template") or ""))
    row.update(project_id=pid, id=request or uuid4())
    if data.get("checkpoint"):
        if row.get("template") != "hetzner-vps" or "profile" in data:
            raise HTTPException(422, "Use an existing Hetzner VPS definition")
        row.update(checkpoint=data["checkpoint"], snapshot_run=data.get("snapshot_run"))
    validate(row)
    row["queued"] = "QUEUED"
    if data.get("recovery"):
        partial.verify(db, row, data["recovery"])
        row["recovery"] = data["recovery"]
        row["queued"] = "REMOVAL_QUEUED"
    if row["intent"] in MAINTENANCE:
        row.update(node_uid=data.get("node_uid"), release=data.get("release"))
    env = db.execute(
        "SELECT definition, revision FROM environments WHERE project_id=%s AND name=%s", (pid, row["environment"])
    ).fetchone()
    if not env:
        raise HTTPException(409, "Unknown environment")
    row["revision"] = env["revision"]
    definition = json.loads(env["definition"])
    try:
        policy = policy_of(store, db, row, definition)
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, f"This environment cannot run from a template: {exc}") from None
    if row["template"] is not None:
        row["template"] = policy["template"]
    row["policy"] = fingerprint(policy)
    row["pinned"] = json.dumps(policy) if row["template"] else None
    result = db.execute(
        """INSERT INTO tf_runs(id,project_id,environment,stack,revision,repo,branch,directory,template,pinned,intent,status,policy)
        SELECT %(id)s,project_id,name,%(stack)s,revision,%(repo)s,%(branch)s,%(directory)s,%(template)s,%(pinned)s,
        %(intent)s,%(queued)s,%(policy)s FROM environments WHERE project_id=%(project_id)s AND name=%(environment)s
        ON CONFLICT DO NOTHING RETURNING id""",
        row,
    ).fetchone()
    if result and row["intent"] not in HOST_ACTIONS:
        db.execute(
            """UPDATE tf_runs SET status='SUPERSEDED' WHERE project_id=%(project_id)s
             AND environment=%(environment)s AND stack=%(stack)s AND status='REVIEW'""",
            row,
        )
    return result


def _log(db, pid, data):
    run = db.execute(
        "SELECT status FROM tf_runs WHERE project_id=%s AND id=%s", (pid, UUID(str(data["id"])))
    ).fetchone()
    if not run:
        raise HTTPException(404, "Unknown run")
    rows = db.execute(
        "SELECT seq,stage,line,at FROM tf_run_logs WHERE run_id=%s AND seq>%s ORDER BY seq LIMIT 500",
        (UUID(str(data["id"])), int(data.get("after") or 0)),
    ).fetchall()
    return {"status": run["status"], "items": rows, "after": rows[-1]["seq"] if rows else int(data.get("after") or 0)}


def operation(store, op, pid, data):
    if not enabled():
        raise HTTPException(503, "Terraform runner disabled")
    with store.state_connection() as db:
        db.row_factory = dict_row
        if op == "infra.tf_runs":
            rows = db.execute(
                """SELECT pinned::jsonb->'recovery' IS NOT NULL AS partial_removal,
                id,environment,stack,template,repo,branch,directory,intent,sha,preview,digest,created,expires,events,
                pinned::jsonb->>'node_name' AS node_name, pinned::jsonb->>'release' AS release,
                coalesce(pinned::jsonb->'agent'->>'tower'='',false) AS needs_route,
                (pinned::jsonb->'agent' IS NOT NULL AND NOT %s) AS needs_core,
                coalesce(pinned::jsonb->>'workload_image'='',false) AS needs_image,
                CASE WHEN status='REVIEW' AND expires<=now() THEN 'EXPIRED' ELSE status END AS status
                FROM tf_runs WHERE project_id=%s ORDER BY created DESC LIMIT 100""",
                (enrollment.core_configured(), pid),
            ).fetchall()
            return {"items": rows}
        if op == "infra.tf_run_log":
            return _log(db, pid, data)
        if op == "infra.tf_plan":
            result = queue_run(store, db, pid, data)
        elif op == "infra.tf_approve":
            target = db.execute("SELECT * FROM tf_runs WHERE project_id=%s AND id=%s AND status='REVIEW' FOR UPDATE", (pid, UUID(data["id"]))).fetchone()
            if target and target["pinned"]:
                pinned = json.loads(target["pinned"])
                enrollment.require_route(pinned)
                if pinned.get("recovery"):
                    partial.verify(db, target, pinned["recovery"])
                    # The normal digest, expiry and revision checks below must also pass.
                    # Both transitions commit together, preserving the exclusive stack index.
                    db.execute("""UPDATE tf_runs SET status='RECONCILED', updated=now(),
                               events=events||' > REMOVAL_APPROVED' WHERE id=%s AND status='UNCERTAIN'""",
                               (pinned["recovery"]["run"],))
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


# --- runner protocol -----------------------------------------------------------------------------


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


def environment_key(db, cipher, pid, environment):
    """The environment's SSH key pair, made on first use; the private half is stored encrypted."""
    aad = f"ssh/{pid}/{environment}".encode()
    row = db.execute(
        "SELECT public_key,private_key FROM environment_keys WHERE project_id=%s AND environment=%s",
        (pid, environment),
    ).fetchone()
    if row is None:
        key = Ed25519PrivateKey.generate()
        private = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
        )
        public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        nonce = os.urandom(12)
        db.execute(
            """INSERT INTO environment_keys(project_id,environment,public_key,private_key) VALUES (%s,%s,%s,%s)
            ON CONFLICT DO NOTHING""",
            (pid, environment, public.decode() + f" xgpu-{pid}-{environment}", nonce + cipher.encrypt(nonce, private, aad)),
        )
        return environment_key(db, cipher, pid, environment)
    blob = bytes(row["private_key"])
    return row["public_key"], cipher.decrypt(blob[:12], blob[12:], aad).decode()


def transition(db, row, status, phase):
    db.execute(
        """UPDATE tf_runs SET status=%s, updated=now(),events=events||' > '||%s::text WHERE id=%s""",
        (status, phase, row["id"]),
    )


def note(db, run_id, stage, lines):
    for line in lines:
        db.execute(
            "INSERT INTO tf_run_logs(run_id,stage,line) VALUES (%s,%s,%s)",
            (run_id, stage, "plugin: " + line),
        )


def claim(store, backend):
    with store.state_connection() as db:
        db.row_factory = dict_row
        db.execute("""UPDATE tf_runs SET status=CASE status WHEN 'APPLYING' THEN 'UNCERTAIN'
            WHEN 'CONFIGURING' THEN 'CONFIGURE_FAILED' ELSE 'FAILED' END,
            events=events||' > TIMEOUT' WHERE status IN ('APPLYING','PLANNING','CONFIGURING','REMOVAL_PLANNING')
            AND updated<now()-interval '25 minutes'""")
        row = db.execute("""SELECT r.*,e.definition,e.revision AS current_rev,r.expires<=now() AS expired
            FROM tf_runs r JOIN environments e ON e.project_id=r.project_id AND e.name=r.environment
            WHERE status IN ('QUEUED','APPROVED','REMOVAL_QUEUED') ORDER BY r.updated LIMIT 1 FOR UPDATE OF r SKIP LOCKED""").fetchone()
        if not row:
            return {}
        apply = row["status"] == "APPROVED"
        configure = row["intent"] in HOST_ACTIONS
        scope = (row["project_id"], row["environment"], row["stack"])
        try:
            definition = json.loads(row["definition"])
            policy = policy_of(store, db, row, definition)
            if (
                row["expired"]
                or row["revision"] != row["current_rev"]
                or fingerprint(policy) != row["policy"]
            ):
                raise ValueError("Stale")
            env = credentials(store, row, policy, definition)
            if apply:
                enrollment.require_route(policy)
                raw = backend.objects.get("plans/" + str(row["id"]), row)
            if row["template"]:
                public, private = environment_key(db, backend.objects.cipher, *scope[:2])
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
        env.update({"TF_HTTP_" + k: address for k in ("ADDRESS", "LOCK_ADDRESS", "UNLOCK_ADDRESS")})
        env.update(
            TF_HTTP_USERNAME=runner,
            TF_HTTP_PASSWORD=password,
            TF_VAR_xgpu_environment=json.dumps(definition),
        )
        job = {
            **{k: row[k] for k in ("id", "repo", "branch", "directory", "intent", "sha", "digest", "template")},
            "plan": base64.b64encode(raw).decode() if apply else None,
            "token": None if row["template"] else policy.get("token"),
        }
        if row["template"]:
            if definition.get("design"):
                job["designer_hcl"] = designer.render(definition)
                env.pop("TF_VAR_xgpu_environment")
            env["TF_VAR_ssh_public_key"] = public
            job["bundle"] = policy["bundle"]
            if policy.get("checkpoint"):
                job["checkpoint"] = policy["checkpoint"]
                if "restore_image" in policy:
                    env["TF_VAR_restore_image"] = policy["restore_image"]
                else:
                    job["snapshot_host"] = policy["snapshot_host"]
            if apply or configure:
                job["ssh_private_key"] = private
        lease = uuid4()
        status = "APPLYING" if apply else "CONFIGURING" if configure else "PLANNING"
        if row["status"] == "REMOVAL_QUEUED":
            status = "REMOVAL_PLANNING"
        transition(db, row, status, status)
        db.execute("UPDATE tf_runs SET lease=%s WHERE id=%s", (lease, row["id"]))
        return {**job, "env": env, "lease": lease}


def _running(db, data, statuses=RUNNING):
    row = db.execute(
        """SELECT r.*,e.definition FROM tf_runs r JOIN environments e ON e.project_id=r.project_id
        AND e.name=r.environment WHERE r.id=%s AND r.lease=%s AND r.status = ANY(%s) FOR UPDATE OF r""",
        (UUID(str(data["id"])), UUID(str(data["lease"])), list(statuses)),
    ).fetchone()
    if not row:
        raise HTTPException(409)
    return row


def log(store, data):
    """Append the runner's redacted lines; any post, even empty, is the run's heartbeat."""
    lines = data.get("lines") or []
    if not isinstance(lines, list) or len(lines) > 200:
        raise HTTPException(413)
    with store.state_connection() as db:
        db.row_factory = dict_row
        row = _running(db, data)
        db.execute("UPDATE tf_runs SET updated=now() WHERE id=%s", (row["id"],))
        for item in lines:
            stage, line = str(item[0]), str(item[1])
            if stage not in PHASES:
                raise HTTPException(400)
            db.execute(
                "INSERT INTO tf_run_logs(run_id,stage,line) VALUES (%s,%s,%s)",
                (row["id"], stage, _LOG_SECRETS.sub(lambda m: (m.group(1) or "") + "[REDACTED]", line)[:2000]),
            )
        return {}


def outputs(svc, data):
    """Check what an approved template apply (or a ``configure`` run) built, take its hosts into the
    inventory, and answer with the stages the runner runs on them next."""
    with svc.store.state_connection() as db:
        db.row_factory = dict_row
        row = _running(db, data, ("APPLYING", "CONFIGURING"))
        if not row["template"]:
            raise HTTPException(409, "Only template stacks report their hosts")
        pinned = json.loads(row["pinned"])
        definition = json.loads(row["definition"])
        destroyed = row["intent"] == "destroy"
        cluster = "kubespray" in pinned["stages"]
        try:
            built = provisioned.checked_outputs(
                data, definition, destroyed=destroyed, maintenance=row["intent"] in cluster_ops.NODE_ACTIONS
            )
            if row["intent"] in MAINTENANCE:
                return cluster_ops.operation(definition, built, pinned)
            if cluster and built.inventory:
                provisioned.preflight(definition, built, pinned["kubespray"]["version"])
            report = provisioned.reconcile(svc, definition, built)
        except (ValidationError, ValueError, PreflightError, PermissionError, AllocationConflict) as exc:
            # answered, not raised: the note must commit; the runner then finishes the run as failed
            note(db, row["id"], "OUTPUTS", [f"refused: {exc}"])
            return {"refused": "The stack's outputs were refused, see the run log"}
        note(db, row["id"], "OUTPUTS", report or ["no hosts"])
        db.execute(
            "UPDATE tf_runs SET hosts=%s WHERE id=%s",
            (json.dumps([dict(h.model_dump(), enroll=h.role != "control_plane" and "infra.agent" in pinned["workloads"][str(h.slot)])
                         for h in built.inventory]), row["id"]),
        )
        if destroyed or not built.inventory:
            return {"stages": []}
        if row["status"] == "APPLYING":
            transition(db, row, "CONFIGURING", "CONFIGURING")
        return {
            "agent": pinned.get("agent"),
            "workload_image": pinned.get("workload_image"),
            "stages": pinned["stages"],
            "ssh_user": pinned["ssh_user"],
            "kubespray": pinned.get("kubespray"),
            "inventory": provisioned.ansible_inventory(definition, pinned["template"], built, cluster=cluster),
        }


def finish(store, backend, data, svc=None):
    with store.state_connection() as db:
        db.row_factory = dict_row
        row = _running(db, data)
        phase = data["phase"]
        if phase not in PHASES:
            raise HTTPException(400)
        status = row["status"]
        if phase != "DONE":
            if status == "CONFIGURING" or (status == "APPLYING" and phase in HOST_PHASES):
                failed = "CONFIGURE_FAILED"
            elif status == "APPLYING" and phase == "APPLY":
                failed = "UNCERTAIN"
            else:
                failed = "FAILED"
            if failed == "UNCERTAIN" and data.get("rescue"):
                raw = base64.b64decode(data["rescue"], validate=True)
                if len(raw) <= LIMIT:
                    nonce = os.urandom(12)
                    encrypted = nonce + backend.objects.cipher.encrypt(nonce, raw, row["id"].bytes)
                    db.execute("UPDATE tf_runs SET rescue=%s WHERE id=%s", (encrypted, row["id"]))
                    phase += "_RESCUE_SAVED"
            transition(db, row, failed, phase + "_FAILED")
            return {}
        if status == "CONFIGURING":
            policy = json.loads(row["pinned"] or "{}")
            if row["intent"] in MAINTENANCE:
                transition(db, row, "MAINTAINED", row["intent"].upper())
                return {}
            if policy.get("agent"):
                if not data.get("registered"):
                    raise HTTPException(409, "Agent registration not confirmed")
                enrollment.acknowledge(db, row)
                note(db, row["id"], "AGENT", ["All compute agents registered with Tower"])
            if svc is not None and row["hosts"]:
                try:
                    other = [h for h in json.loads(row["hosts"]) if not h.get("enroll") and h["role"] != "control_plane"]
                    count = svc.publish_configured(row["project_id"], row["environment"], other)
                except (RuntimeError, ValueError, PermissionError, KeyError):
                    note(db, row["id"], "SYNC", ["Core sync failed. Check project access and retry synchronization."])
                    transition(db, row, "CONFIGURE_FAILED", "SYNC_FAILED")
                    return {}
                if count:
                    note(db, row["id"], "SYNC", [f"Published {count} compute nodes to Core"])
            transition(db, row, "CONFIGURED", "CONFIGURED")
            return {}
        if status == "APPLYING":
            if json.loads(row["pinned"] or "{}").get("checkpoint") == "save" and not db.execute(
                "SELECT 1 FROM vps_snapshots WHERE run_id=%s", (row["id"],)
            ).fetchone():
                raise HTTPException(409, "Snapshot not recorded")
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


def install(app, svc):
    if not enabled():
        return
    store = svc.store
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
        if action == "snapshot":
            with store.state_connection() as db:
                db.row_factory = dict_row
                return snapshots.record(db, _running(db, data, ("APPLYING",)), data)
        if action == "resize":
            with store.state_connection() as db:
                db.row_factory = dict_row
                try:
                    return cluster_ops.resize(store, _running(db, data, ("APPLYING",)), data)
                except (KeyError, ValueError):
                    raise HTTPException(409, "Cluster inventory does not match the resize") from None
        if action == "enroll":
            with store.state_connection() as db:
                db.row_factory = dict_row
                row = _running(db, data, ("CONFIGURING",))
                policy = json.loads(row["pinned"] or "{}")
                if not policy.get("agent") or not row["hosts"] or enrollment.endpoints(db,row["project_id"]) != policy["agent"]:
                    raise HTTPException(409, "Enrollment unavailable or settings changed")
                enrollment.require_route(policy)
                try:
                    return enrollment.deliver(svc, backend.objects.cipher, row)
                except CoreSyncUnavailableError:
                    raise HTTPException(503, "Core inventory sync disabled") from None
                except CoreApiError as exc:
                    code = 403 if exc.status_code in (401, 403) else 502
                    raise HTTPException(code, "Core import failed") from None
        if action == "finish":
            return finish(store, backend, data, svc)
        if action == "outputs":
            return outputs(svc, data)
        if action == "log":
            return log(store, data)
        raise HTTPException(404)
