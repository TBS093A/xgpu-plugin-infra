from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from test_template_runner import CLUSTER

from xgpu_infra import workloads
from xgpu_infra.app import _consumer_of
from xgpu_infra.domain import Consumer


def test_resolution_is_scoped_to_the_worker_pool():
    worker = CLUSTER["pools"][1]
    definition = {
        **CLUSTER,
        "pools": [
            *CLUSTER["pools"],
            dict(worker, slot=1, consumer="artex"),
            dict(worker, slot=3),
        ],
        "design": {"skip_collector": [3]},
    }
    plan = workloads.resolve(definition, "https://otel.example.com")
    assert list(plan["0"]) == [
        "infra.nvidia",
        "infra.toolkit",
        "infra.agent",
        "infra.collector",
    ]
    assert list(plan["1"]) == ["infra.nvidia", "infra.toolkit"]
    assert "infra.agent" in plan["3"] and "infra.collector" not in plan["3"]
    assert "infra.collector" not in workloads.resolve(definition, "")["0"]


def test_publication_requires_own_namespace_and_delegated_project():
    claims = SimpleNamespace(caller_plugin_id="xgpu-harness", project_id=7)
    assert (
        _consumer_of(claims, ("infra:cloud-write",), "infra.publish_workload")
        == Consumer.HARNESS
    )
    with pytest.raises(HTTPException):
        _consumer_of(claims, ("infra:cloud-write",), "infra.save_design_draft")
    item = workloads.WorkloadDefinition(
        id="artex.worker",
        display_name="Worker",
        version="1.0.0",
        targets=["kubernetes"],
        lifecycle=["install"],
    )
    with pytest.raises(HTTPException):
        workloads.publish(
            SimpleNamespace(signed=True, consumer=Consumer.HARNESS, project_id=7),
            workloads.Publish(definition=item.model_dump_json()),
        )
