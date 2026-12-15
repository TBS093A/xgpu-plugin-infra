import json
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from xgpu_infra import gitops, pipelines, templates
from xgpu_infra.github_pr import open_pr


def test_bundle_isolated_by_project_and_stage():
    for template in templates.catalog().values():
        bundle = pipelines.bundle(3, template, "develop")
        assert "projects/3/environments/example" == bundle["root"]
        assert sum(name.endswith(".yml") for name in bundle["files"]) == 3
        assert any(name.endswith(".terraform.lock.hcl") for name in bundle["files"])
        for path, content in bundle["files"].items():
            if path.endswith(".yml"):
                assert "xgpu-p3-example-" in path
                assert "init -backend=false" in content
                assert "apply" not in content
                assert "persist-credentials: false" in content
            else:
                assert path.startswith(bundle["root"] + "/")
        assert bundle["digest"] != pipelines.bundle(4, template, "develop")["digest"]


def test_webhook_rejects_bad_signatures_and_cross_project_reports(monkeypatch):
    repo = {"id": 13, "full_name": "org/test"}
    b = gitops.Binding(
        repo="org/test", repo_id=13, projects=[1, 3], scope="group", secret="x" * 40
    )
    monkeypatch.setattr(gitops, "bindings", lambda: [b])
    with pytest.raises(HTTPException) as exc:
        gitops.ingest(None, json.dumps({"repository": repo}).encode(), "bad")
    assert exc.value.status_code == 403
    run = {
        "event": "pull_request",
        "path": ".github/workflows/xgpu-p3-dev-pre-merge.yml",
    }
    assert not gitops.record(None, b, run, 1)
    run["path"] = ".github/workflows/xgpu-p5-dev-pre-merge.yml"
    assert not gitops.record(None, b, run)


def test_open_pull_request_is_reused():
    api = Mock(return_value=[{"number": 42}])
    assert open_pr(api, "org/test", "main", 1, {"digest": "a" * 64}) == 42
    assert api.call_count == 1


def test_registry_preserves_old_bundles_and_pins_options():
    from xgpu_infra.pipeline_registry import Selection

    source = templates.get("aws-vps")
    original = pipelines.bundle(1, source, "main")
    assert (
        original["digest"]
        == "792a081c7974614e681366d17c0fbad3d3aaf33ebd95e1c6b9ea5f76835ce526"
    )
    policy = Selection(version="1.1.0", gate="high", release="manual")
    preview = pipelines.bundle(1, source, "main", selection=policy)
    assert preview["digest"] != original["digest"]
    workflows = {
        path.split("example-")[-1]: body
        for path, body in preview["files"].items()
        if path.endswith(".yml")
    }
    assert "pull_request:" in workflows["pre-merge.yml"]
    assert "workflow_dispatch:" in workflows["release.yml"]
    assert "tags:" not in workflows["release.yml"]
    assert "push:" in workflows["post-merge.yml"]
    assert all(
        "--severity HIGH,CRITICAL --exit-code 1" in body for body in workflows.values()
    )
    for invalid in [
        {"version": "rogue"},
        {"version": "1.1.0", "gate": "bad"},
        {"post_merge": "manual"},
        {"pre_merge": "manual"},
    ]:
        with pytest.raises(ValueError):
            Selection.model_validate(invalid)
