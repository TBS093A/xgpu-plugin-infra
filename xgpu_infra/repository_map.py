"""Link declared Git sources, generated PRs and workflow evidence to project resources."""

import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from xgpu_infra import workspace

DDL = "ALTER TABLE ci_reports ADD COLUMN evidence jsonb"


class Finding(BaseModel):
    id: str = Field(pattern=r"^[A-Z0-9-]{1,24}-[0-9]{3,8}$")
    severity: Literal["HIGH", "CRITICAL"]


class Evidence(BaseModel):
    stacks: list[str] | None = Field(default=None, max_length=32)
    findings: list[Finding] | None = Field(default=None, max_length=100)
    truncated: bool = False


def attach(db, run, project, repo_id):
    if not run.get("evidence"):
        return
    evidence = Evidence.model_validate(run["evidence"])
    if any(not re.fullmatch("[a-z][a-z0-9-]{0,63}", s) for s in evidence.stacks or []):
        raise ValueError("Invalid stack name")
    db.execute(
        """UPDATE ci_reports SET evidence=coalesce(evidence,'{}'::jsonb)||%s::jsonb
    WHERE project_id=%s AND repo_id=%s AND run_id=%s AND attempt=%s AND revision=%s""",
        (
            json.dumps(evidence.model_dump(exclude_none=True)),
            project,
            repo_id,
            run["id"],
            run["run_attempt"],
            run["head_sha"],
        ),
    )


def mappings(pid, definitions, result, plans):
    environments = {d["name"]: d for d in definitions}
    binding = result["repository"]
    repo = binding["repo"] if binding else None
    mapped = {}

    def add(name, repository, directory, ref, origin, pr=None, stacks=None):
        key = (repository, name, directory)
        if key in mapped:
            return
        env = environments.get(name, {})
        mapped[key] = {
            "environment": name,
            "repo": repository,
            "directory": directory,
            "ref": ref,
            "origin": origin,
            "pr": pr,
            "stacks": stacks or [],
            "definition": {
                k: env.get(k)
                for k in (
                    "kind",
                    "provider",
                    "location",
                    "nodes",
                    "monthly_net",
                    "currency",
                    "revision",
                )
            }
            if env
            else None,
            "plans": [p for p in plans if p["environment"] == name][:5],
        }

    for src in workspace.sources(pid):
        url = src["repo"].removesuffix(".git")
        if re.fullmatch(r"https://github\.com/[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", url):
            add(
                src["environment"],
                url.removeprefix("https://github.com/"),
                src["directory"],
                src["branch"],
                "Runner source",
            )
    for run in result["runs"]:
        name = run["environment"]
        stacks = (run.get("evidence") or {}).get("stacks")
        if stacks:
            add(
                name,
                repo,
                f"projects/{pid}/environments/{name}",
                run["revision"],
                "PR snapshot" if run["pr"] else "CI snapshot",
                run["pr"],
                stacks,
            )
    for change in result["changes"]:
        name = change["environment"]
        add(
            name,
            repo,
            f"projects/{pid}/environments/{name}",
            None,
            "Generated PR",
            change["pr"],
        )
    return list(mapped.values())
