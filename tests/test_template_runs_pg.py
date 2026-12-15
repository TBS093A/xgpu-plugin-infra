"""A template run end to end through the queue: plan, review, approve, apply, outputs, host stages."""

from __future__ import annotations

import base64
import json
import os
import secrets

import pytest
from pydantic import SecretStr
from test_template_runner import CLUSTER, _host, _outputs

from xgpu_infra import runner_settings, runs, templates
from xgpu_infra.ports import FakeCoreInventoryAdapter
from xgpu_infra.postgres import PostgresInventoryStore
from xgpu_infra.service import InfraInventoryService
from xgpu_infra.tfstate import Backend

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_TF_CONFIG"), reason="requires isolated PostgreSQL and S3"
)


class _Profile:
    provider = "hetzner"

    def __init__(self):
        self.credentials = {"token": SecretStr("hcloud-test-token")}

    def secret(self, key):
        return self.credentials[key].get_secret_value()


class _Vault:
    revision = 3

    def __init__(self, _store):
        pass

    def records(self, _pid):
        return {"main": (self.revision, _Profile())}


@pytest.fixture
def queue(monkeypatch, tmp_path):
    monkeypatch.setenv("XGPU_TF_WORKER_KEY", str(tmp_path / "worker-key"))
    monkeypatch.setattr(runs, "Vault", _Vault)
    store = PostgresInventoryStore(os.environ["TEST_INFRA_DSN"])
    backend = Backend(store.state_connection, os.environ["TEST_TF_CONFIG"])
    svc = InfraInventoryService(store=store, core=FakeCoreInventoryAdapter())
    pid = secrets.randbelow(100000000) + 10000
    monkeypatch.setenv("XGPU_CORE_URL", "http://backend:9090")
    monkeypatch.setenv("XGPU_CORE_TOKEN", "test-only")
    monkeypatch.setenv("XGPU_AGENT_TOWER_URLS", "https://tower.example.com")
    monkeypatch.setenv("XGPU_K8S_WORKLOAD_IMAGE", "registry.example.com/train@sha256:" + "a" * 64)
    definition = {**CLUSTER, "project_id": pid}
    with store.state_connection() as db:
        db.execute("INSERT INTO agent_endpoints VALUES (%s, 'https://tower.example.com', '')", (pid,))
        db.execute(
            "INSERT INTO environments VALUES (%s,'dev',1,%s)",
            (pid, json.dumps(definition)),
        )
    return store, backend, svc, pid


def _built(pid, workers=2):
    # machine UIDs are global in the inventory: unique per test project
    return _outputs(
        _host("xgpu-7-dev-cp-0", f"hcloud-{pid}0", "control_plane", "cx32", 10),
        *(
            _host(f"xgpu-7-dev-w-{i}", f"hcloud-{pid}{i + 1}", "worker", "gx11", 11 + i)
            for i in range(workers)
        ),
    )


def _lease(job):
    return {"id": str(job["id"]), "lease": str(job["lease"])}


def _log(store, pid, run_id):
    return [
        row["line"]
        for row in runs.operation(store, "infra.tf_run_log", pid, {"id": run_id})[
            "items"
        ]
    ]


def test_template_plan_apply_and_host_stages(queue):
    store, backend, svc, pid = queue
    queued = runs.operation(
        store, "infra.tf_plan", pid, {"environment": "dev", "intent": "plan"}
    )
    run_id = str(queued["id"])

    job = runs.claim(store, backend)
    assert (
        job["template"] == "hetzner-kubespray"
        and job["bundle"] == templates.bundle_digest()
    )
    assert job["repo"] is None and job["token"] is None
    assert job["env"]["HCLOUD_TOKEN"] == "hcloud-test-token"
    assert job["env"]["TF_VAR_ssh_public_key"].startswith("ssh-ed25519 ")
    assert job["env"]["TF_HTTP_USERNAME"].endswith("-read")
    assert "ssh_private_key" not in job  # a plan never gets the hosts' key

    runs.log(
        store, {**_lease(job), "lines": [["PLAN", "password=hunter22 Plan: 5 to add"]]}
    )
    assert _log(store, pid, run_id) == ["password=[REDACTED] Plan: 5 to add"]
    runs.finish(
        store,
        backend,
        {
            **_lease(job),
            "phase": "DONE",
            "sha": job["bundle"][:40],
            "changes": True,
            "preview": "create hcloud_server.worker",
            "plan": base64.b64encode(b"saved").decode(),
        },
    )
    row = runs.operation(store, "infra.tf_runs", pid, {})["items"][0]
    assert (row["status"], row["template"]) == ("REVIEW", "hetzner-kubespray")
    runs.operation(
        store,
        "infra.tf_approve",
        pid,
        {"id": run_id, "digest": row["digest"], "intent": "plan"},
    )

    job = runs.claim(store, backend)
    assert "OPENSSH PRIVATE KEY" in job["ssh_private_key"]
    assert not job["env"]["TF_HTTP_USERNAME"].endswith("-read")
    plan = runs.outputs(svc, {**_lease(job), **_built(pid)})
    assert plan["stages"] == ["ansible", "kubespray"]
    assert plan["kubespray"]["version"] == templates.kubespray_versions()["default"]
    assert plan["ssh_user"] == "root"
    assert set(plan["inventory"]["all"]["children"]["kube_node"]["hosts"]) == {
        "xgpu-7-dev-w-0",
        "xgpu-7-dev-w-1",
    }
    assert {m["consumer"] for m in svc.list_machines(project_id=pid)} == {"core"}
    with store.state_connection() as db:
        from psycopg.rows import dict_row

        db.row_factory = dict_row
        row = runs._running(db, _lease(job), ("CONFIGURING",))
        workers = runs.enrollment.deliver(svc, backend.objects.cipher, row)
        assert set(workers) == set(plan["inventory"]["all"]["children"]["kube_node"]["hosts"])
    runs.finish(store, backend, {**_lease(job), "phase": "DONE", "registered": True}, svc)
    assert (
        sum(m["core_server_id"] is not None for m in svc.list_machines(project_id=pid))
        == 2
    )
    row = runs.operation(store, "infra.tf_runs", pid, {})["items"][0]
    assert row["status"] == "CONFIGURED"
    assert "plugin: xgpu-7-dev-cp-0: recorded, allocated to core" in _log(
        store, pid, run_id
    )


def test_configure_refused_outputs_and_settings_pin(queue):
    store, backend, svc, pid = queue
    with store.state_connection() as db:
        with pytest.raises(ValueError):
            runner_settings.save(db, pid, {"kubespray_version": "master"})
        assert runner_settings.save(db, pid, {"kubespray_version": "v2.26.0"})[
            "kubespray_tested_version"
        ]

    queued = runs.operation(
        store, "infra.tf_plan", pid, {"environment": "dev", "intent": "configure"}
    )
    job = runs.claim(store, backend)
    assert (
        job["intent"] == "configure" and "OPENSSH PRIVATE KEY" in job["ssh_private_key"]
    )
    answer = runs.outputs(svc, {**_lease(job), **_built(pid, workers=0)})
    assert "refused" in answer
    runs.finish(store, backend, {**_lease(job), "phase": "OUTPUTS"})
    row = runs.operation(store, "infra.tf_runs", pid, {})["items"][0]
    assert row["status"] == "CONFIGURE_FAILED"
    assert any(
        "refused: The stack built" in line
        for line in _log(store, pid, str(queued["id"]))
    )
    assert svc.list_machines(project_id=pid) == []

    # the Kubespray release is pinned when queued: changing it makes a queued run stale
    runs.operation(
        store, "infra.tf_plan", pid, {"environment": "dev", "intent": "plan"}
    )
    with store.state_connection() as db:
        runner_settings.save(db, pid, {"kubespray_version": "v2.27.0"})
    assert runs.claim(store, backend) == {}
    assert (
        runs.operation(store, "infra.tf_runs", pid, {})["items"][0]["status"]
        == "FAILED"
    )


def test_workspace_queue_and_statement_scope(queue):
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import HTTPException

    from xgpu_infra import charges, workspace
    from xgpu_infra.handlers import RawInput

    store, backend, svc, pid = queue
    ctx = SimpleNamespace(svc=svc, project_id=pid)
    request = str(uuid4())
    data = RawInput(environment="dev", intent="plan", request=request)
    assert str(workspace.submit(ctx, data)["id"]) == request
    assert workspace.submit(ctx, data)["id"] == request
    with pytest.raises(HTTPException):
        workspace.submit(
            ctx, RawInput(environment="dev", intent="plan", request=str(uuid4()))
        )
    # The worker queue spans projects. Finish the job before the next test claims one.
    job = runs.claim(store, backend)
    assert str(job["id"]) == request
    runs.finish(store, backend, {**_lease(job), "phase": "INIT"})
    statement = SimpleNamespace(
        statement="environment,provider,month,amount,currency\ndev,hetzner,2026-12,9.12,EUR"
    )
    assert charges.import_statement(ctx, statement)["count"] == 1
    assert charges.import_statement(ctx, statement)["count"] == 1
    with store.state_connection() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cloud_charges WHERE project_id=%s", (pid,)
            ).fetchone()[0]
            == 1
        )
    ctx.project_id = pid + 1
    with pytest.raises(ValueError):
        charges.import_statement(ctx, statement)

@pytest.mark.parametrize("intent", ["health", "backup"])
def test_maintenance_skips_reconciliation_and_enrollment(queue, intent, monkeypatch):
    store, backend, svc, pid = queue
    monkeypatch.delenv("XGPU_K8S_WORKLOAD_IMAGE")
    runs.operation(store, "infra.tf_plan", pid, {"environment": "dev", "intent": intent})
    job = runs.claim(store, backend)
    assert job["intent"] == intent and job["plan"] is None
    plan = runs.outputs(svc, {**_lease(job), **_built(pid)})
    assert plan["stages"] == [intent] and "agent" not in plan
    runs.finish(store, backend, {**_lease(job), "phase": "DONE"}, svc)
    assert svc.list_machines(project_id=pid) == []
    assert runs.operation(store, "infra.tf_runs", pid, {})["items"][0]["status"] == "MAINTAINED"


def test_partial_cleanup_preserves_guard_until_approval(queue, monkeypatch):
    from time import time
    from uuid import uuid4

    from fastapi import HTTPException

    from xgpu_infra import deployment

    store, backend, _, pid = queue
    monkeypatch.setenv("XGPU_TF_CONFIG_FILE", os.environ["TEST_TF_CONFIG"])

    def invoke(action, **data):
        return runs.operation(store, "infra.tf_" + action, pid, data)

    def plan(intent, **extra):
        rid = invoke("plan", environment="dev", template="hetzner-kubespray", intent=intent, **extra)["id"]
        job = runs.claim(store, backend)
        assert job["env"]["TF_HTTP_USERNAME"].endswith("-read")
        runs.finish(store, backend, {
            **_lease(job), "phase": "DONE", "sha": job["bundle"][:40],
            "changes": True, "preview": intent, "plan": base64.b64encode(b"saved").decode(),
        })
        row = invoke("runs")["items"][0]
        return {"id": str(rid), "digest": row["digest"], "intent": intent}

    invoke("approve", **plan("plan"))
    job = runs.claim(store, backend)
    target = (pid, "dev", "main")
    lock = {"runner": job["env"]["TF_HTTP_USERNAME"], "lock_id": str(uuid4())}
    backend.transact(target, "LOCK", **lock, expires=int(time()) + 600)
    state = {"serial": 1, "version": 4, "lineage": str(uuid4()), "outputs": {},
             "resources": [{"mode": "managed", "type": "hcloud_network",
                            "name": "cluster", "instances": [{"attributes": {"id": "secret"}}]}]}
    backend.transact(target, "POST", **lock, raw=json.dumps(state).encode())
    backend.transact(target, "UNLOCK", **lock)
    runs.finish(store, backend, {**_lease(job), "phase": "APPLY"})

    def facts():
        env = {"name": "dev", "revision": 1}
        deployment.annotate(store, pid, [env])
        return env["terraform"][0]

    before = facts()
    assert before["components"]["network"]["count"] == 1
    assert "secret" not in str(before)
    recovery = before["recovery"]
    with pytest.raises(HTTPException):
        plan("destroy", recovery={**recovery, "serial": "0"})
    with pytest.raises(HTTPException):
        plan("plan", recovery=recovery)
    approval = plan("destroy", recovery=recovery)
    assert facts()["check"] == "uncertain"
    with pytest.raises(HTTPException):
        invoke("approve", **{**approval, "digest": "invalid"})
    assert facts()["check"] == "uncertain"
    invoke("approve", **approval)
    destroy = runs.claim(store, backend)
    assert destroy["intent"] == "destroy" and destroy["plan"]
    runs.finish(store, backend, {**_lease(destroy), "phase": "DONE"})
