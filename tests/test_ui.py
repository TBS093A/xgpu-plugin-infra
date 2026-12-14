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
    assert [page["id"] for page in pages] == ["overview", "create", "gitops", "billing", "settings"]
    service = InfraInventoryService(SqliteInventoryStore(":memory:"), FakeCoreInventoryAdapter())
    with TestClient(create_app(service)) as client:
        response = client.post("/operations/execute", json={
            "operation_id": "ui", "operation_name": "infra.workspace_ui", "input": {},
        })
    digest = hashlib.sha256(response.json()["output"]["script"].encode()).digest()
    operations = {op["name"]: op for op in manifest["operations"]}
    for page in pages:
        props = page["layout"][0]["props"]
        assert props["operation"] == "infra.workspace_ui"
        assert props["frame"]["version"] == 2
        assert base64.b64encode(digest).decode() == props["frame"]["sha256"]
        for name in props["operations"]:
            assert not operations[name]["mutating"]
        for action in props["actions"]:
            op = operations[action["operation"]]
            assert op["mode"] == "sync" and op["mutating"] and op["idempotent"]
            assert not op.get("approval_required") and not op.get("admission_required")
    assert pages[-1]["layout"][1]["props"]["sealed_form"]["lookup"]["field"] == "revision"
