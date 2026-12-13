import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from xgpu_infra.app import create_app
from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
from xgpu_infra.service import InfraInventoryService


@pytest.mark.parametrize("engine", ["sqlite", "postgres"])
def test_inventory_survives_restart_and_preserves_site(tmp_path, engine):
    if engine == "postgres":
        dsn = os.getenv("TEST_INFRA_DSN")
        if not dsn:
            pytest.skip("Set TEST_INFRA_DSN to an isolated PostgreSQL test database")
        from xgpu_infra.postgres import PostgresInventoryStore

        def store():
            return PostgresInventoryStore(dsn)
    else:
        def store():
            return SqliteInventoryStore(tmp_path / "test.db")

    core = FakeCoreInventoryAdapter()
    uid = uuid4().hex
    svc = InfraInventoryService(store(), core)
    created = svc.register_site(uid, region="PL")
    assert svc.register_site(uid, region="EU").created_at == created.created_at
    svc.import_host(external_uid=uid, name="host", site=uid, owner_project_id=42,
                    gpu=[{"name": "GPU"}], labels={"type": "vm"}, cpu={"cores": 4})
    reopened = InfraInventoryService(store(), core)
    machine = reopened.store.get_machine(uid)
    assert machine.core_server_id == 1
    assert machine.cpu == {"cores": 4}
    assert machine.gpu == ({"name": "GPU"},)
    assert machine.labels == {"type": "vm"}
    site = next(s for s in reopened.list_sites(42) if s["name"] == uid)
    assert site["region"] == "EU" and site["machine_count"] == 1
    assert uid not in {s["name"] for s in reopened.list_sites(43)}
    assert reopened.sync_site(uid, project_id=43)["total"] == 0
    with pytest.raises(ValueError):
        reopened.import_host(external_uid=uid, name="host", site=uid, owner_project_id=43)


def test_no_simulated_success_without_core(monkeypatch, tmp_path):
    for key in ("XGPU_CORE_URL", "XGPU_CORE_TOKEN", "XGPU_INFRA_DSN", "XGPU_DELEGATION_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XGPU_INFRA_DB", str(tmp_path / "test.db"))
    app = create_app()
    response = TestClient(app).post("/capabilities/infra.host.import", json={
        "name": "test", "external_uid": "host", "site": "lab",
    })
    assert response.status_code == 502
    assert app.state.infra_service.list_machines() == []
    assert app.state.infra_service.list_sites() == []
