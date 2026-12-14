import json
from unittest.mock import Mock
from uuid import uuid4

import boto3
import httpx
import pytest
from fastapi.testclient import TestClient

from xgpu_infra import catalog
from xgpu_infra.app import create_app, load_manifest
from xgpu_infra.catalog import CatalogError, Profile, ServerType
from xgpu_infra.handlers import registry_mismatches
from xgpu_infra.ports import FakeCoreInventoryAdapter
from xgpu_infra.service import InfraInventoryService


def account(provider):
    return Profile(
        project_id=7,
        name="lab",
        provider=provider,
        location="test",
        credentials=dict.fromkeys(
            ["token", "tenant_id", "subscription_id", "cloud_project", "access_key_id", "secret_access_key"],
            "fixture",
        ),
    )


@pytest.mark.parametrize(
    "provider,body,sku",
    [
        (
            "hetzner",
            {
                "server_types": [
                    {
                        "name": "cx",
                        "cores": 2,
                        "memory": 4,
                        "disk": 30,
                        "locations": [{"name": "test", "available": True}],
                    }
                ],
                "meta": {"pagination": {"next_page": None}},
            },
            "cx",
        ),
        (
            "ovh",
            [
                {
                    "id": "uuid",
                    "name": "b2",
                    "vcpus": 2,
                    "ram": 4096,
                    "disk": 50,
                    "gpus": 0,
                    "location": {"region": "test", "regionActivated": True},
                }
            ],
            "uuid",
        ),
        (
            "azure",
            {
                "value": [
                    {
                        "resourceType": "virtualMachines",
                        "name": "D2",
                        "locations": ["test"],
                        "capabilities": [{"name": "vCPUs", "value": "2"}, {"name": "MemoryGB", "value": "4"}],
                    }
                ]
            },
            "D2",
        ),
        (
            "gcp",
            {
                "items": [
                    {
                        "name": "n2",
                        "guestCpus": 2,
                        "memoryMb": 4096,
                        "accelerators": [{"guestAcceleratorCount": 1, "guestAcceleratorType": "L4"}],
                    }
                ]
            },
            "n2",
        ),
    ],
)
def test_regional_adapters(provider, body, sku):
    def respond(request):
        assert request.headers["Authorization"] == "Bearer fixture"
        assert request.url.scheme == "https"
        if request.url.path == "/v1/pricing":
            return httpx.Response(200, json={"pricing": {"currency": "EUR"}})
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        (row,) = catalog.ADAPTERS[provider](account(provider), client)
    assert (row.sku, row.vcpus, row.ram_mib) == (sku, 2, 4096)
    if provider == "gcp":
        assert (row.gpu_count, row.gpu_model) == (1, "L4")


def test_ec2_pagination(monkeypatch):
    ec2 = Mock()
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: ec2)
    ec2.get_paginator.return_value.paginate.return_value = [
        {
            "InstanceTypes": [
                {
                    "InstanceType": name,
                    "VCpuInfo": {"DefaultVCpus": 8},
                    "MemoryInfo": {"SizeInMiB": 16384},
                    "GpuInfo": {"Gpus": [{"Count": 2, "Name": "L4"}]},
                }
            ]
        }
        for name in ("b", "a")
    ]
    rows = catalog.fetch_types(account("aws"))
    ec2.get_paginator.assert_called_once_with("describe_instance_types")
    assert [(r.sku, r.gpu_count) for r in rows] == [("a", 2), ("b", 2)]


def test_reject_foreign_pagination_host():
    def respond(request):
        assert request.url.host == "management.azure.com"
        return httpx.Response(200, json={"value": [], "nextLink": "https://invalid.example/"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client, pytest.raises(CatalogError):
        list(catalog.azure(account("azure"), client))


def test_project_catalog_and_environment_api(monkeypatch, tmp_path, store_factory):
    pid = int(uuid4().hex[:7], 16)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            [
                {
                    "name": "lab",
                    "provider": "gcp",
                    "project_id": pid,
                    "location": "zone-a",
                    "credentials": {"token": "private-fixture"},
                }
            ]
        )
    )
    monkeypatch.setenv("XGPU_CLOUD_PROFILES", str(path))
    monkeypatch.setitem(
        catalog.ADAPTERS,
        "gcp",
        lambda *_: [
            ServerType(sku="gpu", name="GPU", vcpus=8, ram_mib=16384, gpu_count=1),
            ServerType(sku="cpu", name="CPU", vcpus=2, ram_mib=4096),
            ServerType(sku="blocked", name="Unavailable", vcpus=1, ram_mib=512, enabled=False),
        ],
    )
    client = TestClient(create_app(InfraInventoryService(store_factory(), FakeCoreInventoryAdapter())))

    def call(op, project=pid, status=200, **values):
        r = client.post(
            "/operations/execute",
            json={
                "operation_id": "test",
                "operation_name": "infra." + op,
                "input": {"project_id": project, **values},
            },
        )
        assert "private-fixture" not in r.text and '"credentials":' not in r.text
        assert r.status_code == status, r.text
        return r.json().get("output")

    assert registry_mismatches(load_manifest()) == []
    call("list_profiles", project=None, status=403)
    assert not call("list_profiles", project=pid + 1)["items"]
    call("refresh_catalog", profile="lab", project=pid + 1, status=422)
    assert call("refresh_catalog", profile="lab")["type_count"] == 3
    assert len(call("list_server_types", search="gpu")["items"]) == 1
    assert not call("list_server_types", project=pid + 1)["items"]

    def fail(*args):
        raise RuntimeError("private-fixture")

    monkeypatch.setitem(catalog.ADAPTERS, "gcp", fail)
    call("refresh_catalog", profile="lab", status=502)
    assert len(call("list_server_types")["items"]) == 3
    data = {"name": "train", "profile": "lab", "sku": "gpu", "count": 2, "image": "linux", "consumer": "core"}
    call("save_environment", **data, project=pid + 1, status=422)
    call("save_environment", **dict(data, sku="blocked"), status=422)
    call("save_environment", **data, kind="kubespray", status=422)
    vps = call("save_environment", **data)
    assert vps["vcpus"] == 16 and vps["revision"] == 1
    call("save_environment", **data, status=409)
    cluster = call(
        "save_environment",
        **data,
        revision=1,
        kind="kubespray",
        control_plane_count=3,
        control_plane_sku="cpu",
    )
    assert (cluster["vcpus"], cluster["nodes"], cluster["revision"]) == (22, 5, 2)
    assert cluster["state_key"] == f"projects/{pid}/environments/train/terraform.tfstate"
    assert store_factory().environments(pid) == [cluster]
    assert not call("list_environments", project=pid + 1)["items"]


def test_regional_connections_and_costs(monkeypatch, tmp_path, store_factory):
    from xgpu_infra.environments import Environment, ProjectCloud

    pid = int(uuid4().hex[:7], 16)
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps([{
        "name": "dev", "project_id": pid, "provider": "hetzner", "location": "fsn1",
        "allowed_locations": ["hel1"], "credentials": {"token": "private-fixture"},
    }]))
    monkeypatch.setenv("XGPU_CLOUD_PROFILES", str(path))

    def respond(request):
        assert request.headers["Authorization"] == "Bearer private-fixture"
        if request.url.path == "/v1/pricing":
            return httpx.Response(200, json={"pricing": {"currency": "EUR", "primary_ips": [
                {"type": "ipv4", "prices": [{"location":"hel1", "price_monthly":{"net":"0.50"}}]}]}})
        assert request.url.path == "/v1/server_types"
        return httpx.Response(200, json={
            "server_types": [{
                "name": "cx", "cores": 2, "memory": 4, "disk": 30, "architecture": "x86",
                "prices": [{"location": loc, "price_monthly": {"net": rate}, "price_hourly": {"net": "0.011"}}
                           for loc, rate in [("hel1", "5.10"), ("fsn1", "3.01")]],
            }], "meta": {"pagination": {"next_page": None}},
        })

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    cloud = ProjectCloud(store_factory())
    with pytest.raises(ValueError):
        cloud.refresh(pid, "dev@invalid")
    with pytest.raises(ValueError):
        cloud.refresh(pid + 1, "dev@hel1")
    for profile in ("dev", "dev@hel1"):
        cloud.refresh(pid, profile)
    assert cloud.types(pid, "dev")[0]["ipv4_monthly_net"] is None
    assert cloud.types(pid, "dev@hel1")[0]["ipv4_monthly_net"] == "0.50"
    for name, profile in [("one", "dev"), ("two", "dev@hel1")]:
        env = cloud.save(pid, Environment(name=name, profile=profile, sku="cx", count=3, image="linux"))
        assert env["hourly_net"] == "0.033"
    cloud = ProjectCloud(store_factory())
    assert cloud.costs(pid) == [
        {"currency": "EUR", "monthly_net": "24.33", "environments": 2, "nodes": 6}
    ]
    assert not cloud.costs(pid + 1)
    assert "private-fixture" not in str(cloud.store.catalogs(pid))
    cloud.disconnect(pid, "dev@hel1")
    assert len(cloud.types(pid)) == 1
    assert cloud.costs(pid)[0]["monthly_net"] == "24.33"


def test_no_partial_or_mixed_estimates():
    from xgpu_infra.environments import estimate

    pool = {"count": 1, "type": {"monthly_net": "2.50", "currency": "EUR"}}
    assert estimate([pool, {"count": 1, "type": {"currency": "USD"}}]) == {}
    assert "monthly_net" not in estimate([pool, {"count": 2, "type": {"currency": "EUR"}}])
