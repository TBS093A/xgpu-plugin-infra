"""Project workload metadata. Only bundled, reviewed installers may run on hosts."""

import json
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xgpu_infra import provisioned
from xgpu_infra.designer import Design

DDL = """
CREATE TABLE workload_definitions (
 project_id integer NOT NULL, owner text NOT NULL, workload text NOT NULL,
 version text NOT NULL, spec jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id, workload, version)
);
CREATE TABLE designer_drafts (
 project_id integer NOT NULL, template text NOT NULL, revision bigint NOT NULL,
 body jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id, template)
);
"""


class WorkloadDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,30}\.[a-z][a-z0-9-]{0,47}$")
    version: str = Field(pattern=r"^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$")
    display_name: str = Field(min_length=1, max_length=80)
    targets: list[Literal["virtual_machine", "kubernetes"]] = Field(
        min_length=1, max_length=2
    )
    gpu_required: bool = False
    cpu: int = Field(default=1, ge=1, le=4096)
    memory_mib: int = Field(default=128, ge=1, le=16777216)
    requires: list[str] = Field(default_factory=list, max_length=16)
    lifecycle: list[
        Literal["install", "configure", "upgrade", "restart", "uninstall"]
    ] = Field(min_length=1, max_length=5)


def builtin(name, label, *, gpu=False, requires=()):
    return WorkloadDefinition(
        id="infra." + name,
        display_name=label,
        version="1.0.0",
        targets=["virtual_machine", "kubernetes"],
        gpu_required=gpu,
        requires=list(requires),
        lifecycle=["install", "configure"],
    )


BUNDLED = {
    w.id: w
    for w in (
        builtin("nvidia", "NVIDIA driver", gpu=True),
        builtin(
            "toolkit", "NVIDIA Container Toolkit", gpu=True, requires=("infra.nvidia",)
        ),
        builtin("agent", "XGPU Agent"),
        builtin("collector", "OpenTelemetry Collector", requires=("infra.agent",)),
    )
}


def resolve(definition, collector):
    """Pin ordered built-in workloads by pool. Foreign declarations are never shell input."""
    result = {}
    skip = (definition.get("design") or {}).get("skip_collector", [])
    for pool in definition["pools"]:
        if pool["role"] == "control_plane":
            continue
        slot = pool.get("slot", 0)
        agent = provisioned.enroll_agent(definition, pool)
        gpu = pool["type"].get("gpu_count") and (agent or pool["role"] == "worker")
        selected = []
        if gpu:
            selected.append("infra.toolkit")
        if agent:
            selected.append("infra.agent")
            if collector and slot not in skip:
                selected.append("infra.collector")
        versions = {}

        def include(name, versions=versions):
            if name in versions:
                return
            item = BUNDLED[name]
            for dep in item.requires:
                include(dep)
            versions[name] = item.version

        for name in selected:
            include(name)
        result[str(slot)] = versions
    return result


class Publish(BaseModel):
    definition: str = Field(max_length=8192)


def publish(ctx, inp):
    if not ctx.signed or not ctx.consumer or not ctx.project_id:
        raise HTTPException(403, "A delegated consumer plugin is required")
    item = WorkloadDefinition.model_validate_json(inp.definition)
    owner = ctx.consumer.value
    if not item.id.startswith(owner + "."):
        raise HTTPException(403, "Wrong workload namespace")
    if item.id in item.requires or any(dep not in BUNDLED for dep in item.requires):
        raise ValueError("Only built-in prerequisites are supported")
    with ctx.svc.store.state_connection() as db:
        row = db.execute(
            """INSERT INTO workload_definitions(project_id,owner,workload,version,spec)
            VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT(project_id,workload,version)
            DO UPDATE SET spec=excluded.spec WHERE workload_definitions.spec=excluded.spec RETURNING version""",
            (ctx.project_id, owner, item.id, item.version, item.model_dump_json()),
        ).fetchone()
        if not row:
            raise HTTPException(
                409, "This version is immutable. Publish a new version."
            )
    return {"id": item.id, "version": item.version}


def catalog(ctx, _):
    with ctx.svc.store.state_connection() as db:
        rows = db.execute(
            "SELECT owner,spec FROM workload_definitions WHERE project_id=%s ORDER BY workload,created_at DESC",
            (ctx.project_id,),
        ).fetchall()
        drafts = db.execute(
            "SELECT template,revision,body FROM designer_drafts WHERE project_id=%s",
            (ctx.project_id,),
        ).fetchall()
    return {
        "items": [
            dict(w.model_dump(), owner="infra", executable=True)
            for w in BUNDLED.values()
        ]
        + [dict(spec, owner=owner, executable=False) for owner, spec in rows],
        "drafts": {t: dict(body, revision=r) for t, r, body in drafts},
    }


class DraftPool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slot: int = Field(ge=0, le=5)
    count: int = Field(ge=1, le=200)
    consumer: Literal["core", "harness", "artex"]


class DraftInput(BaseModel):
    template: str = Field(max_length=48)
    revision: int = Field(ge=0)
    design: str = Field(max_length=1024)
    pools: str = Field(max_length=1024)
    planes: int = Field(ge=0, le=5)
    name: str = Field(pattern=r"^([a-z][a-z0-9-]{0,47})?$")


def draft_body(inp):
    from xgpu_infra import templates

    template = templates.get(inp.template)
    design = Design.model_validate_json(inp.design)
    raw = json.loads(inp.pools)
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
        raise ValueError("Expected one to six pools")
    pools = [DraftPool.model_validate(p) for p in raw]
    if pools[0].slot != 0 or len({p.slot for p in pools}) != len(pools):
        raise ValueError("Invalid pool numbers")
    if template.kind == "vps" and (len(pools) != 1 or inp.planes):
        raise ValueError("Expected a single VPS pool")
    if template.kind == "kubespray" and inp.planes not in (1, 3, 5):
        raise ValueError("Select 1, 3 or 5 control planes")
    if sum(p.count for p in pools) + inp.planes > 200:
        raise ValueError("Up to 200 nodes")
    return {
        "name": inp.name,
        "planes": inp.planes,
        "design": design.model_dump(),
        "pools": raw,
    }


def save_draft(ctx, inp):
    body = json.dumps(draft_body(inp))
    with ctx.svc.store.state_connection() as db:
        if inp.revision == 0:
            row = db.execute(
                """INSERT INTO designer_drafts(project_id,template,revision,body)
                VALUES (%s,%s,1,%s::jsonb) ON CONFLICT DO NOTHING RETURNING revision""",
                (ctx.project_id, inp.template, body),
            ).fetchone()
        else:
            row = db.execute(
                """UPDATE designer_drafts SET revision=revision+1,body=%s::jsonb,updated_at=now()
                WHERE project_id=%s AND template=%s AND revision=%s RETURNING revision""",
                (body, ctx.project_id, inp.template, inp.revision),
            ).fetchone()
        if not row:
            raise HTTPException(409, "Draft changed. Reload the workspace.")
    return {"revision": row[0]}
