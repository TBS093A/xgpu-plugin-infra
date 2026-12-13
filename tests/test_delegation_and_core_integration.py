"""Receiver-side delegation token verification & Core wire-format integration tests for xgpu-plugin-infra."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

from xgpu_infra.app import create_app


def _mint_core_delegation_token(
    *,
    secret: str,
    audience: str,
    scopes: list[str],
    project_id: int | None = 1,
    ttl_seconds: int = 60,
    now_ts: int | None = None,
    caller_plugin_id: str | None = "xgpu-harness",
) -> str:
    """Mint a delegation token using the exact wire format of xgpu-backend's xgpu.plugins.delegation."""
    iat = int(time.time()) if now_ts is None else int(now_ts)
    payload = {
        "iss": "xgpu-core",
        "aud": audience,
        "actor_type": "user",
        "actor_id": "42",
        "caller_plugin_id": caller_plugin_id,
        "project_id": project_id,
        "scopes": sorted(set(scopes)),
        "correlation_id": "corr-infra-test",
        "iat": iat,
        "exp": iat + ttl_seconds,
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).rstrip(b"=").decode("ascii")
    key = hashlib.sha256(f"xgpu-plugin-delegation-v1:{secret}".encode()).digest()
    sig = base64.urlsafe_b64encode(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()).rstrip(b"=").decode("ascii")
    return f"xgpu_dlg_v1.{body}.{sig}"


def test_infra_enforces_receiver_side_core_delegation_token() -> None:
    secret = "shared-core-plugin-secret-v1"
    client = TestClient(create_app(delegation_secret=secret))

    # /health and /manifest remain reachable for discovery & health polling
    assert client.get("/health").status_code == 200
    assert client.get("/manifest").status_code == 200

    # Missing Bearer token -> 401
    r_missing = client.post("/capabilities/infra.inventory.read", json={"project_id": 1})
    assert r_missing.status_code == 401

    # Tampered signature -> 401
    bad_tok = _mint_core_delegation_token(secret="wrong-secret", audience="xgpu-infra", scopes=["infra:read"])
    r_bad = client.post(
        "/capabilities/infra.inventory.read",
        json={"project_id": 1},
        headers={"Authorization": f"Bearer {bad_tok}"},
    )
    assert r_bad.status_code == 401

    # Expired token -> 401
    expired_tok = _mint_core_delegation_token(
        secret=secret, audience="xgpu-infra", scopes=["infra:read"], now_ts=int(time.time()) - 120, ttl_seconds=60
    )
    r_exp = client.post(
        "/capabilities/infra.inventory.read",
        json={"project_id": 1},
        headers={"Authorization": f"Bearer {expired_tok}"},
    )
    assert r_exp.status_code == 401

    # Wrong audience -> 403
    wrong_aud = _mint_core_delegation_token(secret=secret, audience="xgpu-harness", scopes=["infra:read"])
    r_aud = client.post(
        "/capabilities/infra.inventory.read",
        json={"project_id": 1},
        headers={"Authorization": f"Bearer {wrong_aud}"},
    )
    assert r_aud.status_code == 403

    # Project mismatch -> 403
    proj1_tok = _mint_core_delegation_token(secret=secret, audience="xgpu-infra", scopes=["infra:read"], project_id=1)
    r_proj = client.post(
        "/capabilities/infra.inventory.read",
        json={"project_id": 999},
        headers={"Authorization": f"Bearer {proj1_tok}"},
    )
    assert r_proj.status_code == 403

    # Insufficient scope (infra:read cannot call infra.machine.destroy requiring infra:destroy) -> 403
    r_scope = client.post(
        "/capabilities/infra.machine.destroy",
        json={"external_uid": "host-1", "project_id": 1},
        headers={"Authorization": f"Bearer {proj1_tok}"},
    )
    assert r_scope.status_code == 403

    # Valid Core-signed delegation token -> 200 on both capability and operation
    r_ok_cap = client.post(
        "/capabilities/infra.inventory.read",
        json={"project_id": 1},
        headers={"Authorization": f"Bearer {proj1_tok}"},
    )
    assert r_ok_cap.status_code == 200
    assert "machines" in r_ok_cap.json()

    r_ok_op = client.post(
        "/operations/execute",
        json={"operation_id": "op-1", "operation_name": "infra.list_machines", "input": {"project_id": 1}},
        headers={"Authorization": f"Bearer {proj1_tok}"},
    )
    assert r_ok_op.status_code == 200
    assert r_ok_op.json()["status"] == "SUCCEEDED"


def test_production_startup_requires_delegation_secret(monkeypatch):
    import pytest

    monkeypatch.delenv("XGPU_DELEGATION_SECRET", raising=False)
    monkeypatch.setenv("XGPU_ENV", "production")
    with pytest.raises(RuntimeError, match="XGPU_DELEGATION_SECRET"):
        create_app()

    deferred = create_app(_defer_startup_check=True)
    with pytest.raises(RuntimeError, match="XGPU_DELEGATION_SECRET"), TestClient(deferred):
        pass

    injected = create_app(delegation_secret="programmatic-secret")
    with TestClient(injected) as c:
        assert c.get("/health").status_code == 200




def test_signed_project_filters_omitted_input_and_writer_is_enforced(monkeypatch):
    from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
    from xgpu_infra.service import InfraInventoryService

    service = InfraInventoryService(SqliteInventoryStore(), FakeCoreInventoryAdapter())
    service.import_host(external_uid="other", name="other", site="private", owner_project_id=2)
    client = TestClient(create_app(service, delegation_secret="test"))
    token = _mint_core_delegation_token(
        secret="test", audience="xgpu-infra", scopes=["infra:read", "infra:import"], project_id=1
    )
    auth = {"Authorization": f"Bearer {token}"}
    response = client.post("/capabilities/infra.inventory.read", json={}, headers=auth)
    assert response.json() == {"sites": [], "machines": []}
    monkeypatch.setenv("XGPU_INFRA_WRITERS", "user:1")
    response = client.post("/operations/execute", headers=auth, json={
        "operation_id": "test", "operation_name": "infra.sync_inventory", "input": {"site": "private"}
    })
    assert response.status_code == 403


def test_consumer_discovery_from_signed_caller_and_project():
    from xgpu_infra.domain import Consumer
    from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
    from xgpu_infra.service import InfraInventoryService

    service = InfraInventoryService(SqliteInventoryStore(), FakeCoreInventoryAdapter())
    for name, project, consumer in [
        ("bot", 1, Consumer.HARNESS), ("render", 1, Consumer.ARTEX), ("trainer", 1, Consumer.CORE),
        ("foreign", 2, Consumer.HARNESS), ("free", 1, Consumer.FREE),
    ]:
        service.import_host(external_uid=name, site=name, name=name, owner_project_id=project)
        service.allocate(name, consumer, revision=1)
    client = TestClient(create_app(service, delegation_secret="test"))
    for caller, expected in [("xgpu-harness", "bot"), ("xgpu-artex", "render")]:
        token = _mint_core_delegation_token(
            secret="test", audience="xgpu-infra", scopes=["infra:read"], caller_plugin_id=caller
        )
        result = client.post("/capabilities/infra.inventory.read", json={"consumer": "core"},
                             headers={"Authorization": f"Bearer {token}"}).json()
        assert [m["name"] for m in result["machines"]] == [expected]
        assert [s["name"] for s in result["sites"]] == [expected]
