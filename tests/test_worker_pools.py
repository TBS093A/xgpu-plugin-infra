import json
from types import SimpleNamespace

import pytest
from test_template_runner import BUILT, _host

from xgpu_infra import enrollment, provisioned, workspace
from xgpu_infra.environments import ProjectCloud
from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
from xgpu_infra.service import InfraInventoryService


def test_mixed_worker_pools_and_registration():
    extra = [
        {"slot": 2, "sku": "l40", "count": 1, "consumer": "harness"},
        {"slot": 4, "sku": "l40", "count": 1, "consumer": "artex"},
    ]
    data = {
        "environment": "dev",
        "kind": "kubespray",
        "profile": "main",
        "sku": "gx11",
        "count": 2,
        "control_plane_sku": "cx32",
        "control_plane_count": 1,
        "image": "ubuntu-24.04",
        "consumer": "core",
        "design": json.dumps(
            {"mode": "private_lan", "cidr": "10.42.0.0/16", "subnet": "10.42.0.0/20"}
        ),
        "extra_pools": json.dumps(extra),
    }
    rows = [
        {
            "sku": sku,
            "name": sku,
            "vcpus": 8,
            "ram_mib": 8192,
            "gpu_count": gpus,
            "monthly_net": 100,
            "currency": "EUR",
        }
        for sku, gpus in (("cx32", 0), ("gx11", 2), ("l40", 1))
    ]
    meta = {
        "provider": "hetzner",
        "profile": "main",
        "location": "fsn1",
        "refreshed_at": "today",
    }
    cloud = SimpleNamespace(_snapshots=lambda pid: [(meta, rows)])
    spec = workspace.specification(data)
    definition = ProjectCloud.definition(cloud, 7, spec)
    assert definition["nodes"] == 5 and float(definition["monthly_net"]) == 500
    hosts = [
        *BUILT["inventory"],
        *[
            dict(
                _host(f"w{slot}", f"hcloud-1{slot}", "worker", "l40", 20 + slot),
                slot=slot,
            )
            for slot in (2, 4)
        ],
    ]
    built = provisioned.Outputs.model_validate(dict(BUILT, inventory=hosts))
    built.check(definition, destroyed=False)
    inventory = provisioned.ansible_inventory(
        definition, "hetzner-kubespray", built, cluster=True
    )["all"]
    assert len(inventory["children"]["xgpu_agents"]["hosts"]) == 2
    assert len(inventory["children"]["xgpu_gpu"]["hosts"]) == 4
    assert inventory["hosts"]["w2"]["xgpu_worker_gpus"] == 1
    assert not inventory["hosts"]["w4"]["xgpu_training"]
    svc = InfraInventoryService(
        store=SqliteInventoryStore(":memory:"), core=FakeCoreInventoryAdapter()
    )
    provisioned.reconcile(svc, definition, built)
    assert svc.store.get_machine("hcloud-12").consumer.value == "harness"
    assert svc.store.get_machine("hcloud-14").consumer.value == "artex"
    assert enrollment.required(definition)
    definition["consumer"] = "harness"
    assert not enrollment.required(definition)
    with pytest.raises(ValueError, match="release"):
        provisioned.check_allocations(svc.store, definition)
    with pytest.raises(ValueError, match="unique"):
        ProjectCloud.definition(
            cloud,
            7,
            workspace.specification(dict(data, extra_pools=json.dumps(extra * 2))),
        )
