import json

import httpx
import pytest

from xgpu_infra import snapshots, worker

NODE = {"id": "42", "name": "node"}


def test_only_the_expected_terraform_delete_can_stop_a_host():
    doc = {"resource_changes": [{"type": "hcloud_server", "change": {"actions": ["delete"], "before": NODE}}]}
    assert worker.snapshot_target(doc, "hcloud-42") == NODE
    with pytest.raises(ValueError):
        worker.snapshot_target(doc, "hcloud-41")
    doc["resource_changes"][0]["change"]["actions"].append("create")
    with pytest.raises(ValueError):
        worker.snapshot_target(doc, "hcloud-42")


@pytest.mark.parametrize("fail", ["", "db", "volume", "provider", "wrong_label"])
def test_snapshot_barrier(fail):
    calls = []

    def request(req):
        action = req.url.path.split("/")[-1]
        calls.append(action)
        if action == "42":
            return httpx.Response(200, json={"server": {**NODE, "status": "running" if len(calls) == 1 else "off",
                                                       "volumes": [1] if fail == "volume" else []}})
        if action == "create_image":
            assert json.loads(req.content)["type"] == "snapshot"
            return httpx.Response(201, json={"image": {"id": 99}})
        if action == "99":
            return httpx.Response(200, json={"image": {"type": "snapshot", "disk_size": 40, "image_size": 3,
                "labels": {"xgpu-run": "other" if fail == "wrong_label" else "run"},
                "status": "error" if fail == "provider" else "available"}})
        return httpx.Response(200)

    def save(row):
        assert row == {"image_id": 99, "size_gb": 3, "disk_gb": 40}
        calls.append("save")
        return fail != "db"

    with httpx.Client(transport=httpx.MockTransport(request), base_url="https://example.test/") as client:
        if not fail:
            worker.take_snapshot(client, NODE, "run", save, lambda _: None)
            assert calls == ["42", "shutdown", "42", "create_image", "99", "save"]
        else:
            with pytest.raises(ValueError):
                worker.take_snapshot(client, NODE, "run", save, lambda _: None)
            if fail == "volume":
                assert calls == ["42"]
            else:
                assert calls[-1] == "poweron"


def test_snapshot_policy_is_opt_in_and_template_scoped():
    assert snapshots.policy(None, {}, {}, {}) == {}
    with pytest.raises(ValueError):
        snapshots.policy(None, {"checkpoint": "save"}, {}, {"template": "aws-vps"})
