"""Reviewed pipeline releases. User settings can only select declared controls."""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

DDL = """
CREATE TABLE pipeline_defaults (
 project_id integer PRIMARY KEY, revision bigint NOT NULL, selection jsonb NOT NULL
);
"""

TRIVY = "aquasec/trivy@sha256:af6acf9a6b85dfe389a1941505c0ce9efef52a4719635e1a962f022a3d855daa"
STAGES = {"pre-merge": "pull_request", "post-merge": "push", "release": "push"}
RELEASES = {
    "1.1.0": {
        "label": "Terraform + Trivy",
        "gates": {
            "report": "Report only",
            "critical": "Block critical",
            "high": "Block high and critical",
        },
        "manual": ["post-merge", "release"],
    },
    "1.0.0": {"label": "Terraform validation", "gates": {}, "manual": []},
}


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    version: str = "1.0.0"
    gate: str = ""
    post_merge: Literal["auto", "manual"] = "auto"
    release: Literal["auto", "manual"] = "auto"

    def model_post_init(self, context):
        release = RELEASES.get(self.version)
        if not release or self.gate not in (release["gates"] or {"": ""}):
            raise ValueError("Unsupported pipeline version or severity threshold")
        for stage in STAGES:
            if self.manual(stage) and stage not in release["manual"]:
                raise ValueError("Manual trigger unavailable in this version")

    def manual(self, stage):
        return getattr(self, stage.replace("-", "_"), "auto") == "manual"


class SaveDefaults(BaseModel):
    pipeline: str = Field(max_length=512)
    revision: int = Field(ge=0)


def current(ctx):
    with ctx.svc.store.state_connection() as db:
        row = db.execute(
            "SELECT revision,selection FROM pipeline_defaults WHERE project_id=%s",
            (ctx.project_id,),
        ).fetchone()
    revision, selection = row or (0, Selection().model_dump())
    return {"versions": RELEASES, "revision": revision, "selection": selection}


def save(ctx, inp):
    selection = Selection.model_validate_json(inp.pipeline)
    with ctx.svc.store.state_connection() as db:
        if inp.revision:
            row = db.execute(
                """UPDATE pipeline_defaults SET revision=revision+1,selection=%s::jsonb
            WHERE project_id=%s AND revision=%s RETURNING revision""",
                (selection.model_dump_json(), ctx.project_id, inp.revision),
            ).fetchone()
        else:
            row = db.execute(
                """INSERT INTO pipeline_defaults VALUES (%s,1,%s::jsonb)
            ON CONFLICT DO NOTHING RETURNING revision""",
                (ctx.project_id, selection.model_dump_json()),
            ).fetchone()
        if not row:
            raise HTTPException(409, "Project defaults changed. Refresh before saving.")
    return {"revision": row[0]}


def scan(selection, directory):
    if not selection.gate:
        return ""
    severity = "CRITICAL" if selection.gate == "critical" else "HIGH,CRITICAL"
    exit_code = 0 if selection.gate == "report" else 1
    return f"""
      - name: Scan infrastructure with Trivy ({selection.gate})
        run: |
          docker run --rm -v "$PWD/{directory}:/src:ro" {TRIVY} config --skip-check-update --severity {severity} --exit-code {exit_code} /src
"""
