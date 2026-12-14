import base64
import hashlib

from fastapi.testclient import TestClient

from ui.build import compile_ui
from xgpu_infra.app import create_app, load_manifest
from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
from xgpu_infra.service import InfraInventoryService


def test_ui_distribution_and_digest():
    manifest = load_manifest()
    assert manifest["ui"] == compile_ui()
    pages = manifest["ui"]["sections"][0]["pages"]
    node = next(page for page in pages if page["id"] == "prices")["layout"][0]
    assert node["children"][0]["type"] == "operation_table"
    assert node["props"]["operations"] == ["infra.public_offers"]
    service = InfraInventoryService(SqliteInventoryStore(":memory:"), FakeCoreInventoryAdapter())
    with TestClient(create_app(service)) as client:
        response = client.post("/operations/execute", json={
            "operation_id": "ui", "operation_name": node["props"]["operation"], "input": {},
        })
    digest = hashlib.sha256(response.json()["output"]["script"].encode()).digest()
    assert base64.b64encode(digest).decode() == node["props"]["frame"]["sha256"]


def test_project_catalog_frame_uses_only_declared_actions():
    manifest = load_manifest()
    page = next(p for p in manifest["ui"]["sections"][0]["pages"] if p["id"] == "cloud")
    node = page["layout"][0]
    props = node["props"]
    assert props["frame"]["version"] == 2
    assert props["operations"] == ["infra.list_profiles"]
    writes = {entry["operation"] for entry in props["actions"]}
    assert writes == {"infra.refresh_catalog", "infra.disconnect_profile"}
    operations = {op["name"]: op for op in manifest["operations"]}
    for name in writes:
        op = operations[name]
        assert op["mode"] == "sync" and op["mutating"] and op["idempotent"]
        assert not op.get("approval_required") and not op.get("admission_required")
    service = InfraInventoryService(SqliteInventoryStore(":memory:"), FakeCoreInventoryAdapter())
    with TestClient(create_app(service)) as client:
        response = client.post("/operations/execute", json={
            "operation_id": "cloud-ui", "operation_name": props["operation"], "input": {},
        })
    digest = hashlib.sha256(response.json()["output"]["script"].encode()).digest()
    assert base64.b64encode(digest).decode() == props["frame"]["sha256"]
