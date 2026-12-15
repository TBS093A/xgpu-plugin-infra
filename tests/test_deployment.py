import json

import pytest

from xgpu_infra.deployment import counts, describe


def test_only_managed_instances_count():
    data = {
        "version": 4,
        "serial": 9,
        "lineage": "00000000-0000-0000-0000-000000000001",
        "outputs": {"retained": {}},
        "resources": [{"mode": "data", "instances": [{}]}],
    }
    assert counts(json.dumps(data)) == (0, 0)
    data["resources"].append(
        {
            "mode": "managed",
            "type": "hcloud_server",
            "name": "node",
            "instances": [{}, {"deposed": "old"}],
        }
    )
    assert counts(json.dumps(data)) == (2, 1)


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, "aligned"),
        ({"status": "DRIFT"}, "drift"),
        ({"intent": "plan"}, "synced"),
        ({"intent": "plan", "revision": 1}, "aligned"),
        ({"intent": "plan", "drifted": True}, "drift"),
        ({"active": "UNCERTAIN"}, "uncertain"),
        ({"locked": True}, "busy"),
        ({"status": "FAILED"}, "failed"),
        ({"status": None}, "unchecked"),
    ],
)
def test_state_check(changes, expected):
    row = {
        "stack": "main",
        "serial": 4,
        "active": None,
        "locked": False,
        "intent": "drift",
        "status": "NO_CHANGES",
        "revision": 2,
        "drifted": False,
        "updated": None,
    }
    assert describe({**row, **changes}, 3, 2)["check"] == expected
    assert describe(row, 0, 2)["check"] == "unchecked"
    assert describe(row, None, 2)["check"] == "unknown"
