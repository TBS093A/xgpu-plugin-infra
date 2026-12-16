"""Regional catalog subscriptions and scoped instance recommendations."""

import os
from collections import defaultdict
from decimal import Decimal

import httpx
from pydantic import BaseModel, Field

from xgpu_infra.catalog import CatalogError, Provider, hetzner_regions
from xgpu_infra.comparison import Comparison


class Connection(BaseModel):
    connection: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")


class Requirements(BaseModel):
    provider: Provider
    min_cpu: int = Field(default=1, ge=1, le=4096)
    min_ram_gib: int = Field(default=1, ge=1, le=1048576)
    min_gpu: int = Field(default=0, ge=0, le=256)
    search: str = Field(default="", max_length=100)


def sync(ctx, inp):  # noqa: C901
    """Only subscribe the selected project's effective connection, never another tenant."""
    cloud, pid = ctx.cloud, ctx.project_id
    regions = {
        p.location: (key, rev, p)
        for key, (rev, p) in cloud.vault.records(pid).items()
        if p.name == inp.connection
    }
    if not regions:
        raise ValueError("Unknown connection")
    first = next(iter(regions.values()))[2]
    if first.provider == "hetzner":
        by_region = defaultdict(list)
        try:
            with httpx.Client(timeout=5, follow_redirects=False) as client:
                for location, item in hetzner_regions(first, client, set(regions)):
                    by_region[location].append(item)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            raise CatalogError("Could not read the regional Hetzner catalog") from None
        if not by_region or any(
            len({s.sku for s in rows}) != len(rows) for rows in by_region.values()
        ):
            raise CatalogError("Empty or ambiguous catalog")
        for location, (key, rev, p) in regions.items():
            cloud.store_types(pid, key, rev, p, by_region[location])
        return {"updated": len(regions)}
    if os.getenv("XGPU_CLOUD_AUTO_REFRESH") != "1":
        raise ValueError("Catalog background refresh is disabled")
    # Use the existing leader-elected refresher for region-specific APIs.
    # Preserve the last successful data until the replacement arrives.
    saved = cloud.store.catalogs(pid)
    for location, (key, rev, p) in regions.items():
        old = saved.get(key)
        if (
            old
            and old.get("credential_revision") == rev
            and old.get("location") == location
            and old.get("provider") == p.provider
            and old.get("types")
        ):
            continue
        pending = {
            "profile": key,
            "provider": p.provider,
            "location": location,
            "credential_revision": rev,
            "queued": True,
            "types": [],
        }
        if old is None:
            cloud.store.save_catalog(pid, key, pending)
        else:
            cloud.store.update_snapshot(pid, key, old, pending)
    return {"subscribed": len(regions)}


def rank(rows, requirements):
    """One lowest-priced match per connection, location and currency."""
    query = Comparison(**requirements.model_dump(), order="monthly")
    best = {}
    for row in rows:
        if (
            row["freshness"] != "Current"
            or row["enabled"] is False
            or row.get("bootstrap_issue")
            or not row.get("credential_revision")
            or row["provider"] != requirements.provider
            or not query.matches(row)
        ):
            continue
        price = row.get("monthly_net")
        if price is None or not row.get("currency") or Decimal(price) <= 0:
            continue
        key = (row["profile"], row["location"], row["currency"])
        if key not in best or query.rank(row) < query.rank(best[key]):
            best[key] = row
    return sorted(best.values(), key=query.rank)


def offers(ctx, inp):
    cloud, pid = ctx.cloud, ctx.project_id
    accounts = [
        a
        for a in cloud.accounts(pid)
        if a["provider"] == inp.provider and a.get("credential_revision")
    ]
    rows = rank(cloud.types(pid), inp)
    return {
        "items": rows[:100],
        "matches": len(rows),
        "locations": len(accounts),
        "current": sum(a["status"] == "Current" for a in accounts),
    }
