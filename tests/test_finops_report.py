"""Tests for Infra FinOps consumer attribution (core/harness/artex/unassigned), idle waste & telemetry coverage."""

from __future__ import annotations

from fastapi.testclient import TestClient

from xgpu_infra.app import create_app
from xgpu_infra.domain import Consumer
from xgpu_infra.ports import FakeCoreInventoryAdapter
from xgpu_infra.service import InfraInventoryService


def test_infra_finops_report_attributes_cost_by_consumer_and_detects_waste(store_factory):
    store = store_factory()
    svc = InfraInventoryService(store, FakeCoreInventoryAdapter())
    svc.register_site("lab-main")

    m_core, _ = svc.import_host(
        site="lab-main",
        external_uid="uid-core-1",
        name="gpu-core-01",
        owner_project_id=10,
        gpu=[{"name": "RTX A2000", "memory": 6144}],
        cpu={"cores": 8},
        ram="32GiB",
        labels={"xgpu-telemetry": "otel-dcgm"},
    )
    svc.allocate(m_core.external_uid, Consumer.CORE, revision=m_core.resource_version, project_id=10)

    m_harness, _ = svc.import_host(
        site="lab-main",
        external_uid="uid-harness-1",
        name="agent-harness-01",
        owner_project_id=10,
        gpu=[{"name": "RTX 4090", "memory": 24576}],
        cpu={"cores": 16},
        ram="64GiB",
        labels={"xgpu-hourly-usd": "1.20"},
    )
    svc.allocate(m_harness.external_uid, Consumer.HARNESS, revision=m_harness.resource_version, project_id=10)

    m_artex, _ = svc.import_host(
        site="lab-main",
        external_uid="uid-artex-1",
        name="sec-artex-01",
        owner_project_id=10,
        cpu={"cores": 4},
        ram="16GiB",
    )
    svc.allocate(m_artex.external_uid, Consumer.ARTEX, revision=m_artex.resource_version, project_id=10)

    # Unassigned machine -> flagged as idle waste
    svc.import_host(
        site="lab-main",
        external_uid="uid-idle-1",
        name="spare-gpu-01",
        owner_project_id=10,
        gpu=[{"name": "GTX 960M", "memory": 4096}],
        cpu={"cores": 4},
        ram="16GiB",
    )

    with TestClient(create_app(svc)) as client:
        resp = client.post(
            "/operations/execute",
            json={"operation_id": "finops-1", "operation_name": "infra.finops_report", "input": {"project_id": 10}},
        )
    assert resp.status_code == 200, resp.text
    out = resp.json()["output"]
    assert out["total_machines"] == 4
    assert out["total_monthly_usd"] > 0
    assert out["estimated_monthly_waste_usd"] > 0
    assert out["telemetry_coverage_pct"] == 25.0
    assert len(out["idle_machines"]) == 1
    assert out["idle_machines"][0]["name"] == "spare-gpu-01"

    buckets = {row["consumer"]: row for row in out["by_consumer"]}
    assert buckets["core"]["machines"] == 1
    assert buckets["harness"]["machines"] == 1
    assert buckets["harness"]["hourly_usd"] == 1.2
    assert buckets["artex"]["machines"] == 1
    assert buckets["unassigned"]["machines"] == 1
    assert len(out["recommendations"]) == 2
