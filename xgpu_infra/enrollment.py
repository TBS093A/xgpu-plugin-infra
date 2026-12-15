"""One-time Core credentials for template VPS hosts. No token in operation outputs."""

import json
import os
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from fastapi import HTTPException
from psycopg.rows import dict_row

from xgpu_infra import provisioned
from xgpu_infra.collectors import (
    CollectorProfileRequest,
    TargetKind,
    render_collector_profile,
)
from xgpu_infra.domain import Consumer, ManagementMode

DDL = """
CREATE TABLE agent_endpoints (
 project_id integer PRIMARY KEY, tower text NOT NULL, collector text NOT NULL
);
CREATE TABLE agent_delivery (
 project_id integer NOT NULL, uid text NOT NULL, server_id bigint NOT NULL, tower text NOT NULL,
 pending bytea, issued timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id,uid)
);
"""


def url(value):
    value = value.strip().rstrip("/")
    if not value:
        return ""
    parsed = urlsplit(value)
    if (
        not re.fullmatch(r"https://[a-zA-Z0-9.-]+(:[0-9]+)?(/[a-zA-Z0-9_-]+)*", value)
        or not parsed.hostname
        or parsed.hostname in ("localhost", "backend", "127.0.0.1")
        or parsed.port == 0
    ):
        raise ValueError("Provide the routed HTTPS base URL without credentials")
    return value


def endpoints(db, pid):
    row = (
        db.cursor(row_factory=dict_row)
        .execute(
            "SELECT tower,collector FROM agent_endpoints WHERE project_id=%s", (pid,)
        )
        .fetchone()
    )
    return row or {"tower": "", "collector": ""}


def check_trusted(tower, collector):
    # Project writers must not redirect service credentials or host logs to their own endpoint.
    for value, key in (
        (tower, "XGPU_AGENT_TOWER_URLS"),
        (collector, "XGPU_AGENT_OTLP_URLS"),
    ):
        if value and value not in {
            item.strip().rstrip("/") for item in os.getenv(key, "").split(",")
        }:
            raise HTTPException(
                409, f"Address is not approved by the Infra operator in {key}"
            )


def save(ctx, inp):
    tower, collector = url(inp.tower), url(inp.collector)
    check_trusted(tower, collector)
    with ctx.svc.store.state_connection() as db:
        db.execute(
            """INSERT INTO agent_endpoints VALUES (%s,%s,%s)
            ON CONFLICT(project_id) DO UPDATE SET tower=excluded.tower,collector=excluded.collector""",
            (ctx.project_id, tower, collector),
        )
    return {"tower": tower, "collector": collector}


def workload_image():
    image = os.environ.get("XGPU_K8S_WORKLOAD_IMAGE", "")
    return image if re.fullmatch(r"[a-z0-9][a-z0-9._:/-]+@sha256:[0-9a-f]{64}", image) else ""


def required(definition):
    if definition.get("kind") == "vps":
        return definition.get("consumer") == "core"
    return any(provisioned.enroll_agent(definition, p) for p in definition.get("pools", []))


def core_configured():
    return all(os.getenv(key, "").strip() for key in ("XGPU_CORE_URL", "XGPU_CORE_TOKEN"))


def require_route(policy):
    if "agent" in policy and not policy["agent"]["tower"]:
        raise HTTPException(
            409, "Set a routed Tower URL in Infra settings and create a fresh plan"
        )
    if policy.get("agent"):
        check_trusted(**policy["agent"])
        if not core_configured():
            raise HTTPException(409, "Agent enrollment requires XGPU_CORE_URL and XGPU_CORE_TOKEN on Infra")
        if "workload_image" in policy and (not policy["workload_image"] or policy["workload_image"] != workload_image()):
            raise HTTPException(409, "Set a digest-pinned XGPU_K8S_WORKLOAD_IMAGE and replan")


def deliver(svc, cipher, row):
    """Only running template jobs can enroll the server IDs from their validated outputs."""
    pinned = json.loads(row["pinned"])
    policy = pinned["agent"]
    role = "worker" if "workload_image" in pinned else "vps"
    pid = row["project_id"]
    result = {}
    for host in json.loads(row["hosts"]):
        if not host.get("enroll"):
            continue
        uid = host["external_uid"]
        with svc.store.machine_lock(uid):
            m = svc.store.get_machine(uid)
            if (
                not m
                or m.owner_project_id != pid
                or m.consumer != Consumer.CORE
                or m.management_mode != ManagementMode.MANAGED
                or host["role"] != role
                or m.labels.get("xgpu-role") != role
                or m.labels.get("xgpu-environment") != row["environment"]
                or m.address != host["address"]
            ):
                raise HTTPException(409, "Host allocation changed")
            with svc.store.state_connection() as db:
                db.row_factory = dict_row
                saved = db.execute(
                    """SELECT *,issued > now()-interval '24 hours' AS fresh
                    FROM agent_delivery WHERE project_id=%s AND uid=%s FOR UPDATE""",
                    (pid, uid),
                ).fetchone()
                if saved and saved["tower"] != policy["tower"]:
                    raise HTTPException(409, "Host is bound to another Tower endpoint")
                svc.store.begin_sync(m)
                imported = svc.core.import_host(m)
                sid = imported.server_id
                aad = json.dumps([pid, uid, sid, policy["tower"]]).encode()
                token = imported.agent_token
                if token:
                    nonce = os.urandom(12)
                    encrypted = nonce + cipher.encrypt(nonce, token.encode(), aad)
                    db.execute(
                        """INSERT INTO agent_delivery(project_id,uid,server_id,tower,pending)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(project_id,uid) DO UPDATE SET
                        pending=excluded.pending,issued=now(),server_id=excluded.server_id""",
                        (pid, uid, sid, policy["tower"], encrypted),
                    )
                elif (
                    saved
                    and saved["server_id"] == sid
                    and saved["pending"]
                    and saved["fresh"]
                ):
                    blob = saved["pending"]
                    token = cipher.decrypt(blob[:12], blob[12:], aad).decode()
                if token and not re.fullmatch(r"[a-zA-Z0-9._~+/=-]+", token):
                    raise ValueError("Unsupported credential format")
            svc.store.finish_sync(m, sid, datetime.now(UTC))
            config = None
            if policy["collector"] and "infra.collector" in pinned["workloads"][str(host.get("slot", 0))]:
                config = render_collector_profile(
                    CollectorProfileRequest(
                        target_kind=TargetKind.VM,
                        site=m.site,
                        project_id=pid,
                        server_id=sid,
                        otlp_gateway_endpoint=policy["collector"],
                    )
                )["otel_config"]
            result[host["name"]] = {
                "server_id": sid,
                "token": token,
                "collector": config,
            }
    return result


def acknowledge(db, row):
    for host in json.loads(row["hosts"]):
        if not host.get("enroll"):
            continue
        db.execute(
            "UPDATE agent_delivery SET pending=NULL WHERE project_id=%s AND uid=%s",
            (row["project_id"], host["external_uid"]),
        )
