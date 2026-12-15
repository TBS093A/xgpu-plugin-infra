"""Repository bindings are operator-owned. Project users select only their environment."""

import hashlib
import hmac
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

import httpx
from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, SecretStr, TypeAdapter
from starlette.concurrency import run_in_threadpool

from xgpu_infra import pipeline_registry, pipelines, repository_map, templates
from xgpu_infra.github_pr import open_pr

DDL = """
CREATE TABLE ci_reports (
 project_id integer NOT NULL, repo_id bigint NOT NULL, run_id bigint NOT NULL,
 attempt integer NOT NULL, environment text NOT NULL, stage text NOT NULL,
 revision text NOT NULL, status text NOT NULL, pr integer, started timestamptz NOT NULL,
 updated timestamptz NOT NULL, finished boolean NOT NULL,
 PRIMARY KEY (project_id,repo_id,run_id,attempt)
);
CREATE INDEX ci_recent ON ci_reports(project_id,repo_id,updated DESC);
CREATE TABLE gitops_changes (
 project_id integer NOT NULL, repo_id bigint NOT NULL, digest text NOT NULL,
 environment text NOT NULL, pr integer NOT NULL, created timestamptz DEFAULT now(),
 PRIMARY KEY(project_id,repo_id,digest,pr)
);
"""
CONFIG = Path("/data/gitops.json")


class Binding(BaseModel):
    repo: str = Field(pattern=r"^[a-zA-Z0-9-]+/[a-zA-Z0-9_][a-zA-Z0-9_.-]*$")
    repo_id: int = Field(gt=0)
    branch: str = Field(default="main", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./-]{0,99}$")
    scope: Literal["project", "group"]
    projects: list[int] = Field(min_length=1)
    secret: SecretStr = Field(min_length=32)
    token: SecretStr | None = None


def bindings():
    items = (
        TypeAdapter(list[Binding]).validate_json(CONFIG.read_bytes())
        if CONFIG.exists()
        else []
    )
    ids = [p for b in items for p in b.projects]
    if (
        len(set(ids)) != len(ids)
        or len({b.repo_id for b in items}) != len(items)
        or any(b.scope == "project" and len(b.projects) != 1 for b in items)
    ):
        raise ValueError("Ambiguous repository binding")
    return items


def binding(pid):
    return next((b for b in bindings() if pid in b.projects), None)


class Preview(BaseModel):
    pipeline: str | None = Field(default=None, max_length=512)
    source: str = Field(max_length=90)


class Publish(Preview):
    digest: str = Field(pattern="^[a-f0-9]{64}$")


def render(ctx, inp):
    return render_for(ctx, inp, binding(ctx.project_id))


def render_for(ctx, inp, b):
    pid = ctx.project_id
    selection = (
        pipeline_registry.Selection.model_validate_json(inp.pipeline)
        if inp.pipeline is not None
        else pipeline_registry.Selection.model_validate(
            pipeline_registry.current(ctx)["selection"]
        )
    )
    branch = b.branch if b else "main"
    kind, _, name = inp.source.partition("/")
    if kind == "example":
        return pipelines.bundle(pid, templates.get(name), branch, selection=selection)
    if kind != "env":
        raise ValueError("Select an environment")
    definition = next(
        (
            d
            for d in ctx.cloud.environments(pid)
            if d["name"] == name and d.get("design")
        ),
        None,
    )
    if not definition:
        raise ValueError("Select a saved Designer environment")
    plan = pipelines.bundle(
        pid,
        templates.for_environment(definition),
        branch,
        definition,
        selection=selection,
    )
    if b:
        target = f"{b.repo_id}/{b.repo}/{branch}/{plan['digest']}"
        plan["digest"] = hashlib.sha256(target.encode()).hexdigest()
    return plan


def request(client, method, path, **kwargs):
    try:
        r = client.request(method, path, **kwargs)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as ex:
        raise HTTPException(
            502, "GitHub request failed. Check repository permissions and branch."
        ) from ex


def client_for(b):
    if not b or not b.token:
        raise ValueError("Repository token unavailable")
    return httpx.Client(
        base_url=f"https://api.github.com/repos/{b.repo}/",
        headers={"Authorization": "Bearer " + b.token.get_secret_value()},
        timeout=8,
    )


def publish(ctx, inp):
    pid = ctx.project_id
    b = binding(pid)
    plan = render_for(ctx, inp, b)
    if plan["example"] or not b or plan["digest"] != inp.digest:
        raise ValueError("Review the current saved environment first")
    with client_for(b) as client:
        if (
            request(client, "GET", f"https://api.github.com/repos/{b.repo}")["id"]
            != b.repo_id
        ):
            raise ValueError("Repository identity changed")
        pr = open_pr(
            lambda method, path, **kw: request(client, method, path, **kw),
            b.repo,
            b.branch,
            pid,
            plan,
        )
    with ctx.svc.store.state_connection() as db:
        db.execute(
            "INSERT INTO gitops_changes(project_id,repo_id,digest,environment,pr) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (pid, b.repo_id, inp.digest, inp.source[4:], pr),
        )
    return {"pr": pr}


def record(db, b, run, pid=None):
    match = re.fullmatch(
        r"\.github/workflows/xgpu-p([1-9][0-9]{0,9})-("
        + pipelines.ENV
        + r")-(pre-merge|post-merge|release)\.yml",
        run["path"],
    )
    if not match:
        return False
    project, env, stage = match.groups()
    project = int(project)
    if (
        project not in b.projects
        or (pid and project != pid)
        or (
            run["event"] != pipelines.STAGES[stage]
            and not (run["event"] == "workflow_dispatch" and stage != "pre-merge")
        )
    ):
        return False
    if not re.fullmatch("[0-9a-f]{40}", run["head_sha"]):
        return False
    done = run["status"] == "completed"
    status = run.get("conclusion") if done else run["status"]
    if not status or not re.fullmatch("[a-z_]{1,32}", status):
        return False
    pr = next(
        (
            p["number"]
            for p in run.get("pull_requests", [])
            if p.get("base", {}).get("ref") == b.branch
        ),
        None,
    )
    db.execute(
        """INSERT INTO ci_reports(project_id,repo_id,run_id,attempt,environment,stage,revision,status,pr,started,updated,finished) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (project_id,repo_id,run_id,attempt) DO UPDATE SET
        status=excluded.status,updated=excluded.updated,finished=excluded.finished,pr=coalesce(excluded.pr,ci_reports.pr)
        WHERE NOT ci_reports.finished AND excluded.updated>=ci_reports.updated""",
        (
            project,
            b.repo_id,
            run["id"],
            run["run_attempt"],
            env,
            stage,
            run["head_sha"],
            status,
            pr,
            datetime.fromisoformat(run["created_at"]),
            datetime.fromisoformat(run["updated_at"]),
            done,
        ),
    )
    repository_map.attach(db,run,project,b.repo_id)
    return True


def ingest(store, raw, signature):
    data = json.loads(raw)
    repo = data["repository"]
    b = next(
        (
            x
            for x in bindings()
            if x.repo_id == repo["id"] and x.repo.lower() == repo["full_name"].lower()
        ),
        None,
    )
    if not b or not hmac.compare_digest(
        "sha256="
        + hmac.digest(b.secret.get_secret_value().encode(), raw, "sha256").hex(),
        signature,
    ):
        raise HTTPException(403, "Invalid signature")
    if "workflow_run" not in data:
        return {"accepted": False}
    with store.state_connection() as db:
        return {"accepted": record(db, b, data["workflow_run"])}


def install(app, store):
    @app.post("/hooks/github")
    async def github(request: Request):
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 2_000_000:
                raise HTTPException(413, "Payload too large")
        try:
            return await run_in_threadpool(
                ingest,
                store,
                bytes(body),
                request.headers.get("x-hub-signature-256", ""),
            )
        except (ValueError, TypeError, KeyError) as ex:
            raise HTTPException(400, "Invalid GitHub event") from ex


def reports(ctx, _):
    pid = ctx.project_id
    b = binding(pid)
    definitions=ctx.cloud.environments(pid)
    envs = [d["name"] for d in definitions if d.get("design")]
    result = {
        "environments": envs,
        "registry": pipeline_registry.current(ctx),
        "templates": sorted(templates.catalog()),
        "runs": [],
        "changes": [],
        "repository": None,
    }
    with ctx.svc.store.state_connection() as db:
        plans=db.cursor(row_factory=dict_row).execute("""SELECT environment,stack,revision,intent,status,preview,sha,
            to_char(created AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI') AS created
            FROM tf_runs WHERE project_id=%s AND intent IN ('plan','drift','destroy') ORDER BY created DESC LIMIT 50""",(pid,)).fetchall()
    if not b:
        result["mappings"]=repository_map.mappings(pid,definitions,result,plans)
        return result
    result["repository"] = {
        "repo": b.repo,
        "scope": b.scope,
        "branch": b.branch,
        "connected": bool(b.token),
    }
    with ctx.svc.store.state_connection() as db:
        cursor = db.cursor(row_factory=dict_row)
        result["runs"] = cursor.execute(
            """SELECT run_id,attempt,environment,stage,revision,status,pr,finished,evidence,
        to_char(updated AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI') AS updated,
        extract(epoch FROM updated-started)::integer AS duration
        FROM ci_reports WHERE project_id=%s AND repo_id=%s ORDER BY updated DESC,run_id DESC LIMIT 100""",
            (pid, b.repo_id),
        ).fetchall()
        result["changes"] = cursor.execute(
            """SELECT environment,pr FROM gitops_changes
        WHERE project_id=%s AND repo_id=%s ORDER BY created DESC LIMIT 10""",
            (pid, b.repo_id),
        ).fetchall()
    result["mappings"]=repository_map.mappings(pid,definitions,result,plans)
    return result


def sync(ctx, _):
    pid = ctx.project_id
    b = binding(pid)
    with client_for(b) as client:
        if (
            request(client, "GET", f"https://api.github.com/repos/{b.repo}")["id"]
            != b.repo_id
        ):
            raise ValueError("Repository identity changed")
        runs = request(client, "GET", "actions/runs", params={"per_page": 100})[
            "workflow_runs"
        ]
    with ctx.svc.store.state_connection() as db:
        total = sum(record(db, b, r, pid) for r in runs)
    return {"matched": total}
