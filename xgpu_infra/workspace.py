"""Project view models and commands used by the isolated workspace."""

import json
import os
import re
import time
from pathlib import Path
from threading import Lock
from uuid import UUID

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException
from psycopg.rows import dict_row

from xgpu_infra import deployment, designer, resource_graph, runs, templates
from xgpu_infra.catalog import aws_client
from xgpu_infra.environments import Environment, save_definition

DDL = """
CREATE TABLE cloud_charges (
 project_id integer NOT NULL, environment text NOT NULL, provider text NOT NULL,
 period date NOT NULL, currency text NOT NULL, amount numeric(24,8) NOT NULL,
 PRIMARY KEY(project_id,environment,provider,period,currency),
 FOREIGN KEY(project_id,environment) REFERENCES environments(project_id,name)
);
"""
_lock = Lock()
_cached = {}


def releases():
    with _lock:
        if _cached.get("until", 0) <= time.monotonic():
            try:
                response = httpx.get(
                    "https://api.github.com/repos/kubernetes-sigs/kubespray/releases?per_page=50",
                    timeout=4,
                )
                tags = [
                    r["tag_name"]
                    for r in response.raise_for_status().json()
                    if not r.get("draft")
                    and not r.get("prerelease")
                    and re.fullmatch(r"v\d+\.\d+\.\d+", r["tag_name"])
                ]
                if not tags:
                    raise ValueError("No releases")
                _cached.update(tags=tags, offline=False, until=time.monotonic() + 900)
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                _cached.update(offline=True, until=time.monotonic() + 60)
        return {
            "releases": list(
                dict.fromkeys(
                    [
                        *_cached.get("tags", []),
                        *templates.kubespray_versions()["tested"],
                    ]
                )
            ),
            "offline": _cached["offline"],
        }


def images(ctx, inp):
    profile = ctx.cloud.vault.records(ctx.project_id)[inp.profile][1]
    if profile.provider == "hetzner":
        return {
            "items": [
                {"id": f"ubuntu-{v}", "label": f"Ubuntu {v} LTS"}
                for v in ("24.04", "22.04")
            ]
        }
    if profile.provider != "aws":
        return {"items": []}
    paths = {
        f"/aws/service/canonical/ubuntu/server/noble/stable/current/{arch}/hvm/ebs-gp3/ami-id": arch
        for arch in ("amd64", "arm64")
    }
    try:
        entries = aws_client(profile, "ssm").get_parameters(Names=list(paths))[
            "Parameters"
        ]
    except (ClientError, BotoCoreError):
        return {"items": []}
    return {
        "items": [
            {
                "id": entry["Value"],
                "label": "Ubuntu 24.04 LTS · " + paths[entry["Name"]],
            }
            for entry in entries
            if entry["Name"] in paths
            and re.fullmatch("ami-[0-9a-f]{8,17}", entry["Value"])
        ]
    }


def sources(pid):
    path = os.getenv("XGPU_TF_SOURCES")
    if not path:
        return []
    return [
        {k: item[k] for k in ("repo", "directory", "branch", "stack", "environment")}
        for item in json.loads(Path(path).read_text())
        if item["project_id"] == pid
    ]


def snapshot(ctx, _):
    pid = ctx.project_id
    envs = ctx.cloud.environments(pid)
    deployment.annotate(ctx.svc.store, pid, envs)
    store = ctx.svc.store
    return {
        "environments": envs,
        "machines": ctx.svc.list_machines(project_id=pid),
        "runs": runs.operation(store, "infra.tf_runs", pid, {})["items"]
        if runs.enabled()
        else [],
        "templates": [templates.describe(t) for t in templates.catalog().values()],
    }


def billing(ctx, _):
    pid = ctx.project_id
    actual = []
    if hasattr(ctx.svc.store, "state_connection"):
        with ctx.svc.store.state_connection() as db:
            db.row_factory = dict_row
            actual = db.execute(
                """SELECT environment AS name,provider,to_char(period,'YYYY-MM') AS period,
                currency,amount::text AS monthly_net FROM cloud_charges WHERE project_id=%s ORDER BY period DESC""",
                (pid,),
            ).fetchall()
    return {
        "actual": actual,
        "estimates": [
            {
                k: env.get(k)
                for k in (
                    "provider",
                    "name",
                    "nodes",
                    "monthly_net",
                    "currency",
                    "current_monthly",
                )
            }
            for env in ctx.cloud.environments(pid)
        ],
    }


def specification(data):
    fields = {k: v for k, v in data.items() if k in Environment.model_fields}
    if "extra_pools" in fields:
        fields["extra_pools"] = json.loads(fields["extra_pools"])
    if "design" in fields:
        if data.get("repo"):
            raise ValueError("The Designer supports bundled templates only")
        fields["design"] = designer.Design.model_validate_json(fields["design"])
    return Environment.model_validate({**fields, "name": data["environment"]})


def preview_design(ctx, inp):
    data = json.loads(inp.proposal)
    if inp.extra_pools:
        data["extra_pools"] = inp.extra_pools
    definition = ctx.cloud.definition(ctx.project_id, specification(data))
    template = templates.for_environment(definition, data["template"])
    if not definition.get("design"):
        raise ValueError("Missing design")
    return {"hcl": designer.render(definition), "template": template.id,
            "graph": resource_graph.preview(ctx, definition)}


def submit(ctx, inp):
    data = inp.data()
    pid = ctx.project_id
    store = ctx.svc.store
    request = UUID(data.pop("request"))
    if not runs.enabled():
        raise ValueError("Runner unavailable")
    with store.state_connection() as db:
        db.row_factory = dict_row
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(request),))
        if db.execute(
            "SELECT id FROM tf_runs WHERE project_id=%s AND id=%s", (pid, request)
        ).fetchone():
            return {"id": str(request)}
        if data.get("repo"):
            runs.source({**data, "project_id": pid})
        if "profile" in data:
            if data.get("intent") != "plan":
                raise ValueError("Edits require a new plan")
            spec = specification(data)
            data["environment"] = spec.name
            if not data.get("repo"):
                profile = next(
                    (
                        x
                        for x in ctx.cloud.accounts(pid)
                        if x["profile"] == spec.profile
                    ),
                    None,
                )
                if not profile or not profile.get("credential_revision"):
                    raise ValueError("Select a saved connection")
                templates.for_environment(
                    {
                        "provider": profile["provider"],
                        "kind": spec.kind,
                        "image": spec.image,
                    },
                    data["template"],
                )

            def execute(sql, args):
                return db.execute(sql.replace("?", "%s"), args).fetchall()

            save_definition(
                execute, pid, spec.name, spec.revision, ctx.cloud.definition(pid, spec)
            )
        result = runs.queue_run(store, db, pid, data, request=request)
        if not result:
            raise HTTPException(409, "Unknown environment or busy stack")
        return result
