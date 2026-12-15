from types import SimpleNamespace
from unittest.mock import Mock

from xgpu_infra.connection_pool import Connection, Requirements, rank, sync


def test_rank_limits_to_eligible_offers_and_separates_currency():
    base = {
        "provider": "hetzner",
        "profile": "000@fsn1",
        "location": "fsn1",
        "credential_revision": 2,
        "monthly_net": "10",
        "currency": "EUR",
        "sku": "a",
        "key": "a",
        "enabled": True,
        "freshness": "Current",
        "vcpus": 4,
        "ram_mib": 8192,
        "gpu_count": 1,
    }
    cheaper = dict(base, sku="b", key="b", monthly_net="9.5")
    rows = [
        base,
        cheaper,
        dict(base, profile="group@sin", currency="USD", location="sin"),
    ]
    for invalid in [
        {"enabled": False},
        {"freshness": "Stale"},
        {"credential_revision": 0},
        {"gpu_count": 0},
        {"provider": "aws"},
    ]:
        rows.append({**base, "monthly_net": "1", **invalid})
    result = rank(rows, Requirements(provider="hetzner", min_gpu=1))
    assert [(r["profile"], r["sku"]) for r in result] == [
        ("000@fsn1", "b"),
        ("group@sin", "a"),
    ]


def test_region_subscription_only_for_selected_account(monkeypatch):
    monkeypatch.setenv("XGPU_CLOUD_AUTO_REFRESH", "1")
    cloud = Mock()
    cloud.store.catalogs.return_value = {}
    cloud.vault.records.return_value = {
        f"{n}@{r}": (1, SimpleNamespace(name=n, provider="aws", location=r))
        for n in ("prod", "other")
        for r in ("us-east-1", "eu-west-1")
    }
    ctx = SimpleNamespace(cloud=cloud, project_id=7)
    assert sync(ctx, Connection(connection="prod")) == {"subscribed": 2}
    assert [c.args[:2] for c in cloud.store.save_catalog.call_args_list] == [
        (7, "prod@us-east-1"),
        (7, "prod@eu-west-1"),
    ]
