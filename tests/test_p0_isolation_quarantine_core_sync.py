"""P0 regressions: project isolation from the delegation token, confined quarantine scans, no silent fake Core."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_delegation_and_core_integration import _mint_core_delegation_token

from xgpu_infra.app import build_core_adapter, create_app
from xgpu_infra.domain import Consumer, ManagementMode
from xgpu_infra.ports import (
    DisabledCoreInventoryAdapter,
    FakeCoreInventoryAdapter,
    HttpCoreInventoryAdapter,
    SqliteInventoryStore,
)
from xgpu_infra.quarantine import QuarantinePathError, resolve_quarantine_dir
from xgpu_infra.service import InfraInventoryService

SHARED = "p0-test"  # delegation key shared with the token minter (test value)
ALL_SCOPES = ["infra:read", "infra:import", "infra:destroy", "infra:scan"]
SHA = "b" * 40


def _service() -> InfraInventoryService:
    return InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=FakeCoreInventoryAdapter())


def _auth(project_id: int | None) -> dict[str, str]:
    token = _mint_core_delegation_token(
        secret=SHARED, audience="xgpu-infra", scopes=ALL_SCOPES, project_id=project_id, caller_plugin_id=None
    )
    return {"Authorization": f"Bearer {token}"}


def _execute(client: TestClient, name: str, inp: dict, project_id: int | None):
    return client.post(
        "/operations/execute",
        json={"operation_id": "op", "operation_name": name, "input": inp},
        headers=_auth(project_id),
    )


@pytest.fixture
def seeded():
    svc = _service()
    for uid, project in (("host-a", 1), ("host-b", 2)):
        svc.import_host(
            external_uid=uid,
            name=uid,
            site="lab",
            owner_project_id=project,
            management_mode=ManagementMode.MANAGED,
        )
        svc.allocate(uid, Consumer.CORE, revision=1)
    return TestClient(create_app(svc, delegation_secret=SHARED))


def test_list_machines_is_scoped_to_the_token_project_without_project_in_input(seeded):
    r = _execute(seeded, "infra.list_machines", {}, project_id=1)
    assert r.status_code == 200
    assert [m["external_uid"] for m in r.json()["output"]["items"]] == ["host-a"]

    cap = seeded.post("/capabilities/infra.inventory.read", json={}, headers=_auth(2))
    assert [m["external_uid"] for m in cap.json()["machines"]] == ["host-b"]
    assert [s["name"] for s in cap.json()["sites"]] == ["lab"]


def test_destroy_of_another_projects_machine_is_not_found(seeded):
    r = _execute(seeded, "infra.destroy_machine", {"external_uid": "host-b"}, project_id=1)
    assert r.status_code == 404
    ok = _execute(seeded, "infra.destroy_machine", {"external_uid": "host-a"}, project_id=1)
    assert ok.status_code == 200 and ok.json()["output"]["destroyed"] is True


def test_import_takes_the_token_project_and_cannot_take_over_another_projects_machine(seeded):
    created = _execute(seeded, "infra.import_host", {"external_uid": "host-c", "name": "c", "site": "lab"}, 1)
    assert created.status_code == 200
    assert created.json()["output"]["machine"]["owner_project_id"] == 1

    takeover = _execute(seeded, "infra.import_host", {"external_uid": "host-b", "name": "x", "site": "lab"}, 1)
    assert takeover.status_code == 409


def test_sync_inventory_only_syncs_the_token_projects_machines(seeded):
    r = _execute(seeded, "infra.sync_inventory", {"site": "lab"}, project_id=2)
    assert r.status_code == 200 and r.json()["output"]["total"] == 1


@pytest.mark.parametrize("requested", ["../outside", "/etc", ".", "link/escape"])
def test_quarantine_dir_cannot_leave_the_root(tmp_path: Path, requested: str):
    root = tmp_path / "q"
    (root / "link").mkdir(parents=True)
    (root / "link" / "escape").symlink_to(tmp_path)
    with pytest.raises(QuarantinePathError):
        resolve_quarantine_dir(requested, root)
    assert resolve_quarantine_dir("job-1", root) == (root / "job-1").resolve()


def test_scan_operation_refuses_paths_outside_the_root_and_without_a_root(tmp_path: Path, monkeypatch):
    client = TestClient(create_app(_service(), delegation_secret=SHARED))
    inp = {"repo_url": "https://example.test/r", "commit_sha": SHA, "quarantine_dir": "/etc"}

    monkeypatch.delenv("XGPU_INFRA_QUARANTINE_ROOT", raising=False)
    assert _execute(client, "infra.scan_source", inp, 1).status_code == 503

    monkeypatch.setenv("XGPU_INFRA_QUARANTINE_ROOT", str(tmp_path))
    assert _execute(client, "infra.scan_source", inp, 1).status_code == 422

    job = tmp_path / "job-1"
    job.mkdir()
    (job / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    (job / "leak").symlink_to("/etc/hostname")
    r = _execute(client, "infra.scan_source", {**inp, "quarantine_dir": "job-1"}, 1)
    assert r.status_code == 200, r.text
    coverage = r.json()["output"]["coverage"]
    assert coverage["skipped_symlinks"] == ["leak"]
    assert r.json()["output"]["status"] == "PARTIAL"  # a skipped file never yields CLEAN


def test_core_adapter_is_never_a_silent_fake(monkeypatch):
    monkeypatch.delenv("XGPU_CORE_URL", raising=False)
    assert isinstance(build_core_adapter(), FakeCoreInventoryAdapter)  # explicit dev mode (conftest)

    monkeypatch.delenv("XGPU_PLUGIN_INSECURE_DEV_MODE")
    assert isinstance(build_core_adapter(), DisabledCoreInventoryAdapter)

    monkeypatch.setenv("XGPU_CORE_URL", "http://core:8000")
    monkeypatch.delenv("XGPU_CORE_TOKEN", raising=False)
    with pytest.raises(ValueError, match="XGPU_CORE_TOKEN"):
        build_core_adapter()
    monkeypatch.setenv("XGPU_CORE_TOKEN", "svc-token")
    assert isinstance(build_core_adapter(), HttpCoreInventoryAdapter)


def test_publishing_without_core_fails_with_503_instead_of_pretending(monkeypatch):
    svc = InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=DisabledCoreInventoryAdapter())
    client = TestClient(create_app(svc, delegation_secret=SHARED))
    assert client.get("/health").json()["core_sync"] == "disabled"
    # recording a host needs no Core; publishing it does
    assert _execute(client, "infra.import_host", {"external_uid": "h", "name": "h", "site": "lab"}, 1).status_code == 200
    svc.allocate("h", Consumer.CORE, revision=1)
    r = _execute(client, "infra.sync_inventory", {"site": "lab"}, 1)
    assert r.status_code == 503 and "XGPU_CORE_URL" in r.text
    assert svc.store.get_machine("h").core_server_id is None
