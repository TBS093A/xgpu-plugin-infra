"""On-demand provider discovery. Never treat a quota or region listing as inventory."""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from google.auth.exceptions import GoogleAuthError

from xgpu_infra.catalog import (
    CatalogError,
    Profile,
    _auth,
    _get,
    _identifier,
    _oauth,
    _pages,
    aws_client,
    azure_connection,
    google_headers,
)


def quota(name, limit, used=None):
    if limit is not None and limit < 0:
        limit = None
    remaining = max(limit - used, 0) if limit is not None and used is not None else None
    return {"metric": name, "limit": limit, "used": used, "remaining": remaining}


def _hetzner(p, client, limits):
    if limits:
        yield {"metric": "Project limits unavailable via this API. Check Hetzner Console."}
        return
    for page in _pages():
        data = _get(client, "https://api.hetzner.cloud/v1/locations", headers=_auth(p.secret("token")),
                    params={"page": page, "per_page": 50}).json()
        for item in data["locations"]:
            yield {"location": item["name"], "label": item["city"], "country": item["country"], "network_zone": item.get("network_zone","")}
        if not data["meta"]["pagination"]["next_page"]:
            return


def _aws(p, client, limits):
    if limits:
        paginator = aws_client(p, "service-quotas").get_paginator("list_service_quotas")
        for page in paginator.paginate(ServiceCode="ec2"):
            for item in page["Quotas"]:
                yield quota(item["QuotaName"], item["Value"])
    else:
        for item in aws_client(p, "ec2").describe_regions(AllRegions=True)["Regions"]:
            yield {"location": item["RegionName"], "label": item.get("OptInStatus")}


def _azure(p, client, limits):
    base, headers = azure_connection(p, client)
    path = f"/providers/Microsoft.Compute/locations/{p.location}/usages" if limits else "/locations"
    url = base + path + "?api-version=" + ("2025-04-01" if limits else "2022-12-01")
    for _ in _pages():
        if not url.startswith("https://management.azure.com/"):
            raise CatalogError("Unexpected Azure continuation host")
        doc = _get(client, url, headers=headers).json()
        for item in doc["value"]:
            if limits:
                yield quota(item["name"].get("localizedValue") or item["name"]["value"],
                            item["limit"], item["currentValue"])
            else:
                yield {"location": item["name"], "label": item.get("displayName")}
        url = doc.get("nextLink")
        if not url:
            return


def _ovh(p, client, limits):
    headers = _oauth(p, client, "https://www.ovh.com/auth/oauth2/token", scope="all")
    url = f"https://eu.api.ovh.com/v1/cloud/project/{_identifier(p, 'cloud_project')}/region"
    if limits:
        item = _get(client, f"{url}/{p.location}/quota", headers=headers).json()["instance"]
        for key in ("Instances", "Cores", "Ram"):
            yield quota(key, item["max" + key], item["used" + ("RAM" if key == "Ram" else key)])
    else:
        for location in _get(client, url, headers=headers).json():
            yield {"location": location}


def _gcp(p, client, limits):
    headers = google_headers(p)
    base = f"https://compute.googleapis.com/compute/v1/projects/{_identifier(p, 'cloud_project')}"
    if limits:
        region = p.location.rsplit("-", 1)[0]
        for item in _get(client, f"{base}/regions/{region}", headers=headers).json()["quotas"]:
            yield {**quota(item["metric"], item["limit"], item.get("usage")), "location": region}
        return
    params = {}
    for _ in _pages():
        doc = _get(client, base + "/zones", headers=headers, params=params).json()
        for item in doc.get("items", []):
            yield {"location": item["name"], "label": item["status"]}
        if not doc.get("nextPageToken"):
            return
        params["pageToken"] = doc["nextPageToken"]


def inspect_account(profile: Profile, limits: bool, search: str = "") -> dict:
    adapter = {"aws": _aws, "gcp": _gcp, "azure": _azure, "ovh": _ovh, "hetzner": _hetzner}[profile.provider]
    try:
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            items = list(adapter(profile, client, limits))
    except (httpx.HTTPError, BotoCoreError, ClientError, GoogleAuthError, ValueError, TypeError,
            RuntimeError, KeyError, AttributeError):
        raise CatalogError("Cannot read provider metadata. Check permissions and region.") from None
    timestamp = datetime.now(UTC).isoformat()
    return {"items": [
        {"key": str(i), "provider": profile.provider, "location": profile.location,
         "checked_at": timestamp, **row}
        for i, row in enumerate(items) if search.lower() in str(row).lower()
    ]}
