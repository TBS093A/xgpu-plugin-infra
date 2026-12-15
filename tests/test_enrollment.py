import pytest
from fastapi import HTTPException

from xgpu_infra.enrollment import require_route, required, url


def test_local_plans_need_a_trusted_route_before_approval(monkeypatch):
    assert required({"kind": "vps", "consumer": "core"})
    assert not required({"kind": "vps", "consumer": "harness"})
    require_route({})
    policy = {"agent": {"tower": "", "collector": ""}}
    monkeypatch.setenv("XGPU_CORE_URL", "http://backend:9090")
    monkeypatch.setenv("XGPU_CORE_TOKEN", "test-only")
    monkeypatch.setenv("XGPU_AGENT_TOWER_URLS", "https://tower.example.com/api")
    with pytest.raises(HTTPException):
        require_route(policy)
    policy["agent"]["tower"] = url("https://tower.example.com/api/")
    require_route(policy)
    policy["agent"]["tower"] += "/other"
    with pytest.raises(HTTPException):
        require_route(policy)
    with pytest.raises(ValueError):
        url("http://backend:9090")


def test_agent_approval_requires_core_even_with_trusted_tower(monkeypatch):
    tower = "https://tower.example.com"
    monkeypatch.setenv("XGPU_AGENT_TOWER_URLS", tower)
    monkeypatch.setenv("XGPU_CORE_URL", "http://backend:9090")
    monkeypatch.delenv("XGPU_CORE_TOKEN", raising=False)
    require_route({})
    with pytest.raises(HTTPException, match="XGPU_CORE_TOKEN"):
        require_route({"agent": {"tower": tower, "collector": ""}})
