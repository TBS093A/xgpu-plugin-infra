"""Package C: destroy retires the host in Core (two-phase), mode changes go through Core, ops run sync."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from xgpu_infra.app import create_app, load_manifest
from xgpu_infra.domain import Consumer, Machine, ManagementMode
from xgpu_infra.ports import (
    CoreApiError,
    FakeCoreInventoryAdapter,
    HttpCoreInventoryAdapter,
    SqliteInventoryStore,
)
from xgpu_infra.service import InfraInventoryService


def _setup(mode: ManagementMode = ManagementMode.MANAGED):
    core = FakeCoreInventoryAdapter()
    svc = InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=core)
    svc.import_host(external_uid="vm-1", name="vm-1", site="lab", owner_project_id=1, management_mode=mode)
    svc.allocate("vm-1", Consumer.CORE, revision=1)
    svc.sync_site("lab")  # published: Core knows the host
    return TestClient(create_app(svc)), svc, core


def _execute(client: TestClient, name: str, inp: dict):
    return client.post("/operations/execute", json={"operation_id": "op", "operation_name": name, "input": inp})


def test_destroy_waits_for_core_to_drain_then_retires_and_forgets():
    client, svc, core = _setup()
    core.running_attempts["vm-1"] = 2

    draining = _execute(client, "infra.destroy_machine", {"external_uid": "vm-1"})
    assert draining.status_code == 409 and "draining" in draining.text
    assert svc.store.get_machine("vm-1") is not None  # kept until Core parked it

    core.running_attempts["vm-1"] = 0
    done = _execute(client, "infra.destroy_machine", {"external_uid": "vm-1"})
    assert done.status_code == 200, done.text
    assert done.json()["output"] == {"destroyed": True, "retired_in_core": True, "external_uid": "vm-1"}
    assert svc.store.get_machine("vm-1") is None
    assert core.calls[-1] == {"external_plugin_id": "xgpu-infra", "external_uid": "vm-1"}


def test_promotion_and_demotion_go_through_core_and_bump_the_revision():
    client, svc, core = _setup(ManagementMode.OBSERVE_ONLY)
    before = svc.store.get_machine("vm-1").resource_version
    promoted = _execute(client, "infra.change_management_mode", {"external_uid": "vm-1", "management_mode": "execution"})
    assert promoted.status_code == 200, promoted.text
    out = promoted.json()["output"]
    assert out["changed"] is True and out["previous_mode"] == "observe-only"
    assert out["machine"]["management_mode"] == "execution" and out["machine"]["resource_version"] == before + 1
    assert svc.store.get_machine("vm-1").management_mode == ManagementMode.EXECUTION
    assert core.calls[-1]["management_mode"] == "execution"

    same = _execute(client, "infra.change_management_mode", {"external_uid": "vm-1", "management_mode": "execution"})
    assert same.json()["output"]["changed"] is False

    bad = _execute(client, "infra.change_management_mode", {"external_uid": "vm-1", "management_mode": "root"})
    assert bad.status_code == 422


def test_a_core_refusal_keeps_the_local_mode_and_reaches_the_caller():
    client, svc, core = _setup(ManagementMode.EXECUTION)

    def refuse(machine: Machine):
        raise CoreApiError(409, "Host runs 1 attempt(s): drain it before demoting it to observe-only")

    core.import_host = refuse  # type: ignore[method-assign]
    r = _execute(client, "infra.change_management_mode", {"external_uid": "vm-1", "management_mode": "observe-only"})
    assert r.status_code == 409 and "drain" in r.text
    assert svc.store.get_machine("vm-1").management_mode == ManagementMode.EXECUTION


def test_http_adapter_maps_core_errors_and_treats_an_unknown_host_as_retired(monkeypatch):
    adapter = HttpCoreInventoryAdapter("http://core", "token")
    machine = Machine(external_uid="vm-1", name="vm-1", site="lab")
    responses = {
        "/compute/v1/retire-host": httpx.Response(404, json={"detail": "Imported host not found"}),
        "/compute/v1/import-host": httpx.Response(403, json={"detail": "Credential lacks required scope 'infra:import'"}),
    }

    def fake_post(url, **_kw):
        path = url.removeprefix("http://core")
        return responses[path]

    monkeypatch.setattr(httpx, "post", fake_post)
    assert adapter.retire_host(machine).retired is True
    with pytest.raises(CoreApiError) as exc:
        adapter.import_host(machine)
    assert exc.value.status_code == 403 and "infra:import" in str(exc.value)

    def unreachable(url, **_kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", unreachable)
    with pytest.raises(CoreApiError) as exc:
        adapter.retire_host(machine)
    assert exc.value.status_code == 502


def test_operations_are_declared_sync_like_they_run_and_the_ui_offers_the_mode_change():
    manifest = load_manifest()
    modes = {op["name"]: op["mode"] for op in manifest["operations"]}
    assert set(modes.values()) == {"sync"}  # every handler answers in the request; none calls back
    page = next(p for p in manifest["ui"]["sections"][0]["pages"] if p["id"] == "machines")
    table = next(node for node in page["layout"] if node["type"] == "operation_table")
    assert {"infra.change_management_mode", "infra.destroy_machine"} <= {
        a["operation"] for a in table["props"]["row_actions"]
    }
