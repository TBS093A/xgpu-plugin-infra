"""Public Terraform facts for Overview. Never return resources, attributes or outputs."""

import os
import re
from functools import lru_cache

from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from psycopg.rows import dict_row

from xgpu_infra import partial
from xgpu_infra.tfstate import Backend, parse

# Compare the check start against the committed version, not its finish:
# a concurrent state write must invalidate any in-flight observation.
QUERY = """
SELECT s.environment,s.stack,v.serial,v.digest,v.object_key,
       l.fence IS NOT NULL AS locked,a.status AS active,
       c.status,c.updated,c.intent,c.revision,c.preview ~ '(^|, )drift ' AS drifted, t.template
FROM tf_stacks s
LEFT JOIN LATERAL (
    SELECT serial,digest,object_key,created FROM tf_versions WHERE stack_id=s.id
    ORDER BY serial DESC LIMIT 1
) v ON true
LEFT JOIN tf_locks l ON l.stack_id=s.id AND l.released IS NULL
LEFT JOIN LATERAL (
    SELECT status FROM tf_runs WHERE project_id=s.project_id AND environment=s.environment
    AND stack=s.stack AND status IN ('REMOVAL_QUEUED','REMOVAL_PLANNING','QUEUED','PLANNING','APPROVED','APPLYING','CONFIGURING','UNCERTAIN')
    ORDER BY created DESC LIMIT 1
) a ON true
LEFT JOIN LATERAL (
    SELECT status,updated,intent,revision,preview FROM tf_runs WHERE project_id=s.project_id
    AND environment=s.environment AND stack=s.stack AND created >= v.created
    AND intent IN ('drift','plan') ORDER BY created DESC LIMIT 1
) c ON true
LEFT JOIN LATERAL (
    SELECT template FROM tf_runs WHERE project_id=s.project_id AND environment=s.environment
    AND stack=s.stack AND intent='plan' AND events LIKE '%% > APPLYING%%'
    ORDER BY created DESC LIMIT 1
) t ON true
WHERE s.project_id=%s ORDER BY s.environment,s.stack
"""


COMPONENTS = {
    "hcloud_network": "network", "hcloud_network_subnet": "subnet",
    "hcloud_firewall": "firewall", "hcloud_ssh_key": "key",
    "aws_vpc": "network", "aws_key_pair": "key", "aws_nat_gateway": "nat",
    "aws_internet_gateway": "internet", "aws_security_group.nodes": "firewall",
    "aws_subnet.nodes": "subnet", "aws_subnet.edge": "edge", "aws_instance.jump": "jump",
}


def component(resource, instance):
    kind, name = resource.get("type"), resource.get("name")
    if kind in ("hcloud_server", "aws_instance"):
        if name == "extra_worker":
            match = re.fullmatch(r"([1-9][0-9]*)-[0-9]+", str(instance.get("index_key")))
            return "pool" + match[1] if match else None
        if name in ("node", "control_plane", "worker"):
            return "vps" if name == "node" else name
    return COMPONENTS.get(f"{kind}.{name}", COMPONENTS.get(kind))


def inventory(raw):
    managed = nodes = 0
    parts = {}
    for resource in parse(raw)["resources"]:
        if resource.get("mode") != "managed":
            continue
        for instance in resource["instances"]:
            managed += 1
            if instance.get("deposed"):
                continue
            key = component(resource, instance)
            if not key:
                continue
            part = parts.setdefault(key, {"count": 0, "tainted": 0})
            if instance.get("status") == "tainted":
                part["tainted"] += 1
            else:
                part["count"] += 1
                nodes += int(key in ("control_plane", "worker", "vps") or key.startswith("pool"))
    return managed, nodes, parts


def counts(raw):
    return inventory(raw)[:2]


@lru_cache(maxsize=512)
def _count(config, scope, key, digest):
    # Immutable encrypted objects. Only cache counts, never the cleartext.
    objects = Backend(None, config).objects
    return inventory(objects.get(scope, {"object_key": key, "digest": digest}))


def describe(row, count, revision):
    check = "unchecked"
    status = row["status"]
    if row["active"] or row["locked"]:
        check = "uncertain" if row["active"] == "UNCERTAIN" else "busy"
    elif count is None:
        check = "unknown" if row["serial"] is not None else "unchecked"
    elif status == "FAILED":
        check = "failed"
    elif status == "DRIFT" or row["drifted"]:
        check = "drift"
    elif count and status == "NO_CHANGES":
        check = (
            "synced"
            if row["intent"] == "plan" and row["revision"] == revision
            else "aligned"
        )
    elif status == "REVIEW":
        check = "pending"
    return {
        "stack": row["stack"],
        "serial": row["serial"],
        "managed": count,
        "check": check,
        "active": row["active"],
        "checked_at": row["updated"].isoformat()
        if row["updated"] and status in ("NO_CHANGES", "DRIFT", "REVIEW", "FAILED")
        else None,
    }


def annotate(store, pid, environments):
    config = os.getenv("XGPU_TF_CONFIG_FILE")
    if not config or not environments:
        return
    by_name = {env["name"]: env for env in environments}
    for env in environments:
        env["terraform"] = []
    with store.state_connection() as db:
        db.row_factory = dict_row
        rows = db.execute(QUERY, (pid,)).fetchall()
    for row in rows:
        env = by_name.get(row["environment"])
        if env is None:
            continue
        count = nodes = None
        if row["serial"] is not None:
            scope = f"{pid}/{row['environment']}/{row['stack']}"
            try:
                count, nodes, parts = _count(config, scope, row["object_key"], row["digest"])
            except (
                BotoCoreError,
                ClientError,
                HTTPException,
                InvalidTag,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ):
                pass  # An unreadable state is unknown, never empty.
        facts = describe(row, count, env["revision"])
        if row["template"] and nodes is not None:
            facts.update(nodes=nodes, components=parts, template=row["template"])
            if count and facts["check"] == "uncertain" and not row["locked"]:
                with store.state_connection() as db:
                    db.row_factory = dict_row
                    recovery = partial.candidate(db, (pid, row["environment"], row["stack"]))
                    if recovery and recovery["serial"] == str(row["serial"]):
                        facts["recovery"] = recovery
        env["terraform"].append(facts)
