import httpx
import pytest

from xgpu_infra import worker


def node(actions, sku="cax11"):
    return {"type": "hcloud_server", "change": {
        "actions": actions, "after": {"server_type": sku, "location": "hel1"}
    }}


@pytest.mark.parametrize("available", [True, False, None])
def test_check_placement(monkeypatch, available):
    calls = []

    def get(client, path, params):
        calls.append((path, params))
        rows = [{"name": "hel1", "available": available}] if available is not None else []
        return httpx.Response(200, request=httpx.Request("GET", "https://example.test"),
                              json={"server_types": [{"name": "cax11", "locations": rows}]})

    monkeypatch.setattr(httpx.Client, "get", get)
    changes = [node(["delete"], "old"), node(["update"]), node(["no-op"])]
    worker.check_placement({"resource_changes": changes}, "", print)
    assert not calls
    doc = {"resource_changes": [*changes, node(["delete", "create"]), node(["create"])]}
    if available:
        worker.check_placement(doc, "", print)
    else:
        with pytest.raises(ValueError, match="cax11 in hel1"):
            worker.check_placement(doc, "", print)
    assert calls == [("server_types", {"name": "cax11"})]
