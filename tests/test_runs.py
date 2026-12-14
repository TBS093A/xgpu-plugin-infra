import base64
import json
import os
import secrets
from uuid import uuid4

import pytest
from fastapi import HTTPException

from xgpu_infra import runs, worker
from xgpu_infra.postgres import PostgresInventoryStore
from xgpu_infra.tfstate import Backend

SOURCE = {
    "project_id": 10,
    "repo": "https://example.test/team/network.git",
    "branch": "main",
    "directory": "infra/network",
    "environment": "dev",
    "stack": "main",
    "intent": "plan",
}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("directory", "../x"),
        ("repo", "https://secret@example.test/a"),
        ("branch", "--upload-pack"),
        ("intent", "apply"),
    ],
)
def test_invalid_source(field, value):
    with pytest.raises(HTTPException):
        runs.validate({**SOURCE, field: value})


def test_preview_filters_attributes():
    resource = {
        "address": 'server.instance["private"]',
        "change": {"actions": ["delete", "create"], "before": {"token": "hidden"}},
    }
    assert (
        worker.preview({"resource_changes": [resource]})
        == "delete/create server.instance"
    )
    with pytest.raises(ValueError):
        worker.preview({"resource_changes": [resource] * 500})


@pytest.mark.skipif(
    not os.getenv("TEST_TF_CONFIG"), reason="requires isolated PostgreSQL and S3"
)
def test_approval_and_recovery(monkeypatch, tmp_path):
    store = PostgresInventoryStore(os.environ["TEST_INFRA_DSN"])
    backend = Backend(store.state_connection, os.environ["TEST_TF_CONFIG"])
    pid = secrets.randbelow(100000000) + 10000
    spec = {**SOURCE, "project_id": pid}
    cfg = tmp_path / "sources"
    cfg.write_text(json.dumps([spec]))
    monkeypatch.setenv("XGPU_TF_SOURCES", str(cfg))
    monkeypatch.setenv("XGPU_TF_WORKER_KEY", str(tmp_path / "worker-key"))
    with store.state_connection() as db:
        db.execute("INSERT INTO environments VALUES (%s,'dev',1,'{}')", (pid,))

    def queue():
        runs.operation(store, "infra.tf_plan", pid, spec)
        job = runs.claim(store, backend)
        assert job["env"]["TF_HTTP_USERNAME"].endswith("-read")
        return {"id": str(job["id"]), "lease": str(job["lease"])}

    def review():
        job = queue()
        runs.finish(
            store,
            backend,
            {
                **job,
                "phase": "DONE",
                "sha": "a" * 40,
                "changes": True,
                "preview": "create demo",
                "plan": base64.b64encode(b"saved").decode(),
            },
        )
        row = runs.operation(store, "infra.tf_runs", pid, {})["items"][0]
        return {"id": job["id"], "digest": row["digest"], "intent": "plan"}

    def reject(data, project=pid):
        with pytest.raises(HTTPException):
            runs.operation(store, "infra.tf_approve", project, data)

    approval = review()
    reject(approval, pid + 1)
    reject({**approval, "digest": "bad"})
    reject({**approval, "intent": "destroy"})
    with store.state_connection() as db:
        db.execute("UPDATE environments SET revision=2 WHERE project_id=%s", (pid,))
    reject(approval)
    approval = review()
    runs.operation(store, "infra.tf_approve", pid, approval)
    reject(approval)
    job = runs.claim(store, backend)
    assert base64.b64decode(job["plan"]) == b"saved"
    data = {
        "id": approval["id"],
        "lease": str(job["lease"]),
        "phase": "APPLY",
        "rescue": base64.b64encode(b"emergency").decode(),
    }
    with pytest.raises(HTTPException):
        runs.finish(store, backend, {**data, "lease": str(uuid4())})
    runs.finish(store, backend, data)
    with pytest.raises(HTTPException):
        runs.operation(store, "infra.tf_plan", pid, spec)
    with store.state_connection() as db:
        status, blob = db.execute(
            "SELECT status,rescue FROM tf_runs WHERE id=%s", (approval["id"],)
        ).fetchone()
        assert status == "UNCERTAIN"
        assert (
            backend.objects.cipher.decrypt(blob[:12], blob[12:], job["id"].bytes)
            == b"emergency"
        )
