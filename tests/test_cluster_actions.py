import json

import pytest
from test_template_runner import BUILT, CLUSTER

from xgpu_infra import cluster, provisioned, worker
from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
from xgpu_infra.service import InfraInventoryService


def test_node_identity_and_resize():
    store = SqliteInventoryStore(":memory:")
    svc = InfraInventoryService(store=store, core=FakeCoreInventoryAdapter())
    built = provisioned.Outputs.model_validate(BUILT)
    provisioned.reconcile(svc, CLUSTER, built)
    row = {
        "project_id": 7,
        "environment": "dev",
        "template": "hetzner-kubespray",
        "intent": "drain",
        "node_uid": "hcloud-3",
    }
    for invalid in (
        {"node_uid": "hcloud-1"},
        {"project_id": 8},
        {"environment": "prod"},
    ):
        with pytest.raises(ValueError):
            cluster.policy(store, {**row, **invalid}, {})
    pinned = dict(
        cluster.policy(store, row, {}), template=row["template"], ssh_user="root"
    )
    plan = cluster.operation(CLUSTER, built, pinned)
    assert plan["inventory"]["all"]["vars"]["xgpu_target"] == "xgpu-7-dev-w-1"
    one = dict(CLUSTER, pools=[CLUSTER["pools"][0], dict(CLUSTER["pools"][1], count=1)])
    row.update(intent="plan", definition=json.dumps(one), pinned=json.dumps(pinned))
    plan = cluster.resize(store, row, dict(BUILT, removed=["hcloud-3"]))
    assert (
        plan["inventory"]["all"]["vars"]["xgpu_retiring"][0]["name"] == "xgpu-7-dev-w-1"
    )
    with pytest.raises(ValueError):
        cluster.resize(store, row, dict(BUILT, removed=["hcloud-1"]))


def test_worker_resize_does_not_replace_control_plane():
    item = {
        "type": "aws_instance",
        "name": "worker",
        "change": {"actions": ["delete"], "before": {"id": "i-123"}},
    }
    assert worker.removed_workers({"resource_changes": [item]}) == ["aws-i-123"]
    with pytest.raises(ValueError):
        worker.removed_workers({"resource_changes": [dict(item, name="control_plane")]})
    assert set(worker.MAINTENANCE) == set(cluster.MAINTENANCE)
    with pytest.raises(ValueError):
        cluster.policy(
            None, {"intent": "upgrade", "release": "v2.27.0"}, {"version": "v2.26.0"}
        )
