import json
from datetime import date
from types import SimpleNamespace

from xgpu_infra import charges, workspace


def test_git_catalog_never_returns_tokens(monkeypatch, tmp_path):
    p = tmp_path / "sources"
    p.write_text(
        json.dumps(
            [
                {
                    "project_id": 1,
                    "repo": "https://example.test/a",
                    "branch": "main",
                    "stack": "main",
                    "directory": ".",
                    "environment": "lab",
                    "token": "redacted",
                }
            ]
        )
    )
    monkeypatch.setenv("XGPU_TF_SOURCES", str(p))
    assert "token" not in workspace.sources(1)[0]
    assert workspace.sources(2) == []


def test_release_picker(monkeypatch):
    monkeypatch.setattr(workspace, "_cached", {})
    rows = [
        {"tag_name": "v9.0.0"},
        {"tag_name": "v9.1.0", "prerelease": True},
        {"tag_name": "master"},
    ]
    response = SimpleNamespace(json=lambda: rows)
    monkeypatch.setattr(
        workspace.httpx,
        "get",
        lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: response),
    )
    tags = workspace.releases()["releases"]
    assert "v9.0.0" in tags and "master" not in tags and "v9.1.0" not in tags


def test_cost_scope():
    def get(**kw):
        assert kw["TimePeriod"]["End"] == "2027-01-01"
        assert kw["Filter"]["And"] == [
            {"Tags": {"Key": "xgpu-project", "Values": ["2"]}},
            {"Tags": {"Key": "xgpu-environment", "Values": ["lab"]}},
        ]
        return {
            "ResultsByTime": [
                {"Total": {"UnblendedCost": {"Amount": "12.01", "Unit": "USD"}}}
            ]
        }

    (row,) = charges.aws_totals(
        SimpleNamespace(get_cost_and_usage=get), 2, "lab", date(2026, 12, 1)
    )
    assert row["amount"] == "12.01"


def test_invalid_release_falls_back(monkeypatch):
    monkeypatch.setattr(workspace, "_cached", {})

    def fail(*args, **kwargs):
        raise ValueError

    monkeypatch.setattr(workspace.httpx, "get", fail)
    assert workspace.releases()["offline"]
