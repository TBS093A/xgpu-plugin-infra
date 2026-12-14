from unittest.mock import Mock, patch

import httpx
import pytest

from xgpu_infra.capacity import inspect_account
from xgpu_infra.catalog import CatalogError, Profile
from xgpu_infra.comparison import Comparison
from xgpu_infra.rates import gpu_quantity


def profile(provider):
    return Profile(project_id=2, name="lab", location="us-east1-a", provider=provider,
                   credentials=dict.fromkeys(["token", "subscription_id", "tenant_id", "cloud_project"], "fixture"))


def test_cost_comparison_filters_before_paging():
    rows = [{"key": name, "currency": currency, "hourly_net": price, "gpu_count": gpu, "availability": state,
             "ram_mib": 16384, "location": "eu", "gpu_model": "L4"}
            for name, currency, price, gpu, state in [
                ("a", "USD", "10", 2, "Available"), ("b", "USD", "2", 1, "Listed"),
                ("c", "EUR", "9", 1, "Unknown"), ("d", None, None, None, "Unknown")]]
    result = Comparison().page(rows)
    assert [row["key"] for row in result["items"]] == ["c", "b", "a", "d"]
    assert Comparison(min_gpu=1, market="EU", search="l4", min_ram_gib=16).page(rows)["total"] == 3
    assert Comparison(available_only=True).page(rows)["total"] == 1
    assert Comparison(min_ram_gib=17).page(rows)["total"] == 0
    assert Comparison(currency="usd", max_hourly="3").page(rows)["items"] == [rows[1]]
    assert Comparison(order="gpu", offset=1).page(rows, 1)["next_offset"] == 2
    with pytest.raises(ValueError):
        Comparison(max_hourly="1").page(rows)


def test_other_accelerators_are_not_gpus():
    for sku in ("dl2q.24xlarge", "inf1.xlarge", "trn1.2xlarge"):
        assert gpu_quantity(sku, "8") is None
    for sku in ("p4d.24xlarge", "g5.xlarge", "gr6.4xlarge"):
        assert gpu_quantity(sku, "4") == 4


@pytest.mark.parametrize("provider,doc,expected", [
    ("azure", {"value": [{"name": {"value": "cores"}, "limit": 4, "currentValue": 1}]}, 3),
    ("gcp", {"quotas": [{"metric": "GPUS", "limit": 0, "usage": 0}]}, 0),
    ("ovh", {"instance": {"maxInstances": 10, "usedInstances": 7, "maxCores": -1, "usedCores": 4,
                          "maxRam": 32768, "usedRAM": 4096}}, 3),
])
def test_limits(provider, doc, expected):
    with patch.object(httpx.Client, "get") as get:
        get.return_value.raise_for_status.return_value.json.return_value = doc
        rows = inspect_account(profile(provider), True)["items"]
        assert rows[0]["remaining"] == expected
        if provider == "ovh":
            assert rows[1]["remaining"] is None
        if provider == "gcp":
            assert get.call_args.args[0].endswith("/regions/us-east1")


def test_aws_applied_limit_does_not_imply_unused_capacity():
    aws = Mock()
    aws.get_paginator.return_value.paginate.return_value = [{"Quotas": [{"QuotaName": "vCPU", "Value": 64}]}]
    with patch("xgpu_infra.capacity.aws_client", return_value=aws):
        row = inspect_account(profile("aws"), True)["items"][0]
        assert row["limit"] == 64 and row["remaining"] is None


def test_provider_failure_never_echoes_credentials():
    with patch.object(httpx.Client, "get", side_effect=httpx.ReadTimeout("fixture")):
        with pytest.raises(CatalogError) as err:
            inspect_account(profile("hetzner"), False)
        assert "fixture" not in str(err.value)


def test_conditional_download_and_last_good_snapshot():
    from xgpu_infra.rates import download

    old = {"etag": '"same"', "prices": {"a": "2.00"}, "as_of": "old"}
    with patch.object(httpx.Client, "stream") as stream:
        stream.return_value.__enter__.return_value.status_code = 304
        result = download("aws", "eu-central-1", old)
        assert stream.call_args.kwargs["headers"]["If-None-Match"] == old["etag"]
        assert result["prices"] == old["prices"] and result["as_of"] != "old"


def test_retries_preserve_rates_and_fresh_feeds_are_skipped():
    from datetime import UTC, datetime

    from xgpu_infra.refresh import Refresher

    cloud = Mock()
    cloud.store.active_catalogs.return_value = []
    cloud.store.rates.return_value = [
        ("aws", "a", {"as_of": datetime.now(UTC).isoformat()}), ("azure", "b", {}), ("ovh", "PL", {}),
    ]
    with patch("xgpu_infra.rates.download", side_effect=[ValueError(), {"prices": {"a": "1"}}]) as fetch:
        Refresher(cloud).rates()
        assert fetch.call_count == 2
        cloud.store.save_rates.assert_called_once_with("ovh", "PL", {"prices": {"a": "1"}})


def test_refresh_cannot_restore_disconnected_catalog(store_factory):
    from uuid import uuid4

    store = store_factory()
    pid = int(uuid4().hex[:6], 16)
    old = {"provider": "gcp", "refreshed_at": "old"}
    store.save_catalog(pid, "lab", old)
    new = {**old, "refreshed_at": "new"}
    store.update_snapshot(pid, "lab", old, new)
    assert store.catalogs(pid)["lab"] == new
    store.clear_catalog(pid, "lab")
    store.update_snapshot(pid, "lab", new, old)
    assert not store.catalogs(pid)
