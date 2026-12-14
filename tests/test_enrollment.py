import pytest
from fastapi import HTTPException

from xgpu_infra.enrollment import require_route, required, url


def test_local_plans_need_a_trusted_route_before_approval(monkeypatch):
    assert required({"kind": "vps", "consumer": "core"})
    assert not required({"kind": "vps", "consumer": "harness"})
    require_route({})
    policy = {"agent": {"tower": "", "collector": ""}}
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
