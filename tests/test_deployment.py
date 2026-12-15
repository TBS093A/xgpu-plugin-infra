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


def test_component_counts_are_scoped_to_worker_slots_and_exclude_data_and_deposed():
    from xgpu_infra.deployment import inventory

    data = {"version": 4, "serial": 2, "lineage": "00000000-0000-0000-0000-000000000001",
            "outputs": {}, "resources": [
                {"mode": "managed", "type": "aws_instance", "name": "extra_worker",
                 "instances": [{"index_key": "2-1"}, {"index_key": "3-0", "status": "tainted"},
                               {"index_key": "2-0", "deposed": "old"}]},
                {"mode": "managed", "type": "aws_instance", "name": "jump", "instances": [{}]},
                {"mode": "data", "type": "aws_instance", "name": "node", "instances": [{}]},
            ]}
    managed, nodes, parts = inventory(json.dumps(data))
    assert (managed, nodes) == (4, 1)
    assert parts == {"pool2": {"count": 1, "tainted": 0}, "pool3": {"count": 0, "tainted": 1},
                     "jump": {"count": 1, "tainted": 0}}
