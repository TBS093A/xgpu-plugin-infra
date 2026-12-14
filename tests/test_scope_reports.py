from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from xgpu_infra import group_profiles, repository_map, vault


def test_project_override_and_moving_between_groups(monkeypatch):
    store = Mock()
    scope = group_profiles.Scope(2, 10, "A", False)
    store.group_scope.return_value = scope
    monkeypatch.setattr(vault, "profiles", lambda _: {})
    v = vault.Vault(store)
    v._decode = Mock(side_effect=[{"dev": (1, "shared")}, {}, {"dev": (1, "shared")}, {"dev": (1, "local")}, {}])
    assert v.records(3)["dev"] == (scope.revision(1), "shared")
    assert v.records(4)["dev"] == (1, "local")
    store.group_scope.return_value = None
    assert not v.records(3)
    assert scope.revision(1) != group_profiles.Scope(2, 11, "B", False).revision(1)
    assert scope.revision(1) != scope.revision(2)


def test_group_write_needs_admin(monkeypatch):
    monkeypatch.setattr(group_profiles, "group", lambda _: group_profiles.Scope(2, 10, "A", False))
    with pytest.raises(HTTPException) as exc:
        group_profiles.challenge(SimpleNamespace(), None)
    assert exc.value.status_code == 403


def test_repository_snapshot_is_not_a_deployment(monkeypatch):
    monkeypatch.delenv("XGPU_TF_SOURCES", raising=False)
    report = {"repository": {"repo": "org/test"}, "runs": [
        {"revision": "b" * 40, "pr": 1, "environment": "example", "evidence": {"stacks": ["aws-vps"]}}
    ], "changes": []}
    item = repository_map.mappings(7, [], report, [])[0]
    assert item["definition"] is None
    assert item["directory"] == "projects/7/environments/example"
    assert item["origin"] == "PR snapshot"
