from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from xgpu_infra.app import create_app
from xgpu_infra.domain import AllocationConflict, Consumer
from xgpu_infra.ports import (
    DisabledCoreInventoryAdapter,
    FakeCoreInventoryAdapter,
    SqliteInventoryStore,
)
from xgpu_infra.service import InfraInventoryService, MachineOwnershipError


def test_inventory_survives_restart_and_preserves_site(store_factory):
    store = store_factory
    core = FakeCoreInventoryAdapter()
    uid = uuid4().hex
    svc = InfraInventoryService(store(), core)
    created = svc.register_site(uid, region="PL")
    assert svc.register_site(uid, region="EU").created_at == created.created_at
    svc.import_host(external_uid=uid, name="host", site=uid, owner_project_id=42,
                    gpu=[{"name": "GPU"}], labels={"type": "vm"}, cpu={"cores": 4})
    svc.allocate(uid, Consumer.CORE, revision=1, project_id=42)
    assert svc.sync_site(uid, project_id=42)["created"] == 1
    reopened = InfraInventoryService(store(), core)
    machine = reopened.store.get_machine(uid)
    assert machine.core_server_id == 1 and machine.consumer == Consumer.CORE
    assert reopened.sync_site(uid, project_id=42)["updated"] == 1
    current = reopened.store.get_machine(uid)
    released = reopened.allocate(uid, Consumer.FREE, revision=current.resource_version, drained=True)
    # releasing a Core host retires it in Core (drain, then park with the agent token revoked)
    assert released["consumer"] == "unassigned"
    assert core.calls[-1] == {"external_plugin_id": "xgpu-infra", "external_uid": uid}
    assert machine.cpu == {"cores": 4}
    assert machine.gpu == ({"name": "GPU"},)
    assert machine.labels == {"type": "vm"}
    site = next(s for s in reopened.list_sites(42) if s["name"] == uid)
    assert site["region"] == "EU" and site["machine_count"] == 1
    assert uid not in {s["name"] for s in reopened.list_sites(43)}
    assert reopened.sync_site(uid, project_id=43)["total"] == 0
    with pytest.raises(MachineOwnershipError):
        reopened.import_host(external_uid=uid, name="host", site=uid, owner_project_id=43)


def test_no_simulated_success_without_core(tmp_path):
    # Without a Core API the adapter is disabled (the fake exists only in the explicit dev mode)
    service = InfraInventoryService(SqliteInventoryStore(tmp_path / "test.db"), DisabledCoreInventoryAdapter())
    app = create_app(service)
    response = TestClient(app).post("/capabilities/infra.host.import", json={
        "name": "test", "external_uid": "host", "site": "lab",
    })
    assert response.status_code == 200
    service.allocate("host", Consumer.CORE, revision=1)
    response = TestClient(app).post("/operations/execute", json={
        "operation_id": "sync", "operation_name": "infra.sync_inventory", "input": {"site": "lab"}
    })
    assert response.status_code == 503
    assert service.store.get_machine("host").core_server_id is None


def test_exclusive_assignment_and_release():
    core = FakeCoreInventoryAdapter()
    svc = InfraInventoryService(SqliteInventoryStore(), core)
    for name in ("core", "harness", "artex", "free"):
        svc.import_host(external_uid=name, site="lab", name=name)
        if name != "free":
            svc.allocate(name, Consumer(name), revision=1)
    assert not core.calls
    assert svc.sync_site("lab")["total"] == 1
    assert [row["external_uid"] for row in core.calls] == ["core"]
    with pytest.raises(AllocationConflict):
        svc.allocate("harness", Consumer.ARTEX, revision=2)
    with pytest.raises(AllocationConflict):
        svc.allocate("harness", Consumer.FREE, revision=2)
    svc.allocate("harness", Consumer.FREE, revision=2, drained=True)
    with pytest.raises(AllocationConflict):
        svc.allocate("harness", Consumer.ARTEX, revision=1)
    svc.allocate("harness", Consumer.ARTEX, revision=3)
    assert svc.store.get_machine("harness").consumer == Consumer.ARTEX


def test_two_operators_cannot_allocate_the_same_host(store_factory):
    core = FakeCoreInventoryAdapter()
    uid = uuid4().hex
    services = [InfraInventoryService(store_factory(), core) for _ in range(2)]
    services[0].import_host(external_uid=uid, name=uid, site=uid)
    barrier = Barrier(2)

    def attempt(service, consumer):
        barrier.wait(timeout=5)
        try:
            return service.allocate(uid, consumer, revision=1)["consumer"]
        except AllocationConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, services, [Consumer.HARNESS, Consumer.ARTEX]))
    winners = [value for value in results if value]
    assert winners == [services[0].store.get_machine(uid).consumer.value]


def test_failed_withdrawal_keeps_core_assignment(monkeypatch):
    core = FakeCoreInventoryAdapter()
    svc = InfraInventoryService(SqliteInventoryStore(), core)
    svc.import_host(external_uid="host", name="host", site="lab")
    svc.allocate("host", Consumer.CORE, revision=1)
    svc.sync_site("lab")
    # Core still drains the host's work: the release is refused and the Core allocation kept
    core.running_attempts["host"] = 2
    with pytest.raises(AllocationConflict):
        svc.allocate("host", Consumer.FREE, revision=3, drained=True)
    assert svc.store.get_machine("host").consumer == Consumer.CORE
