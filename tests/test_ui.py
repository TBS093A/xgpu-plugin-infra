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
