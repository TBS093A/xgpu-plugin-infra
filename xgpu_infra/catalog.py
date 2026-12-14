"""Regional compute catalogs. Profiles are operator-managed, never operation inputs."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from google.auth.exceptions import GoogleAuthError
from pydantic import BaseModel, ConfigDict, Field, SecretStr

Provider = Literal["hetzner", "aws", "ovh", "azure", "gcp"]


Location = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,63}$")]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(gt=0)
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")
    provider: Provider
    location: Location
    ovh_markets: dict[Location, str] = Field(default_factory=dict)
    allowed_locations: list[Location] = Field(default_factory=list, max_length=512)
    location_filter: str | None = None
    credentials: dict[str, SecretStr] = Field(exclude=True, repr=False)

    def secret(self, key: str) -> str:
        value = self.credentials[key].get_secret_value()
        if not value:
            raise ValueError("Missing credential")
        return value


class ServerType(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    name: str
    vcpus: int = Field(gt=0)
    ram_mib: int = Field(gt=0)
    disk_gb: int | None = None
    gpu_count: int | None = None
    gpu_model: str | None = None
    enabled: bool | None = None
    rate_market: str | None = None
    rate_as_of: str | None = None
    architecture: str | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    hourly_net: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=10)
    monthly_net: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=10)
    ipv4_monthly_net: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=10)
    ipv4_hourly_net: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=10)


class CatalogError(RuntimeError):
    pass


def profiles(project_id: int) -> dict[str, Profile]:
    path = os.getenv("XGPU_CLOUD_PROFILES")
    if not path:
        return {}
    result = {}
    try:
        for record in json.loads(Path(path).read_text(encoding="utf-8")):
            item = Profile.model_validate(record)
            if item.project_id == project_id:
                if item.name in result:
                    raise ValueError("Duplicate profile")
                result[item.name] = item
    except (OSError, ValueError, TypeError):
        raise CatalogError("Check cloud profile configuration") from None
    return result


class CatalogAdapter(Protocol):
    def __call__(self, profile: Profile, client: httpx.Client) -> Iterator[ServerType]: ...


def _get(client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
    return client.get(url, **kwargs).raise_for_status()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _pages():
    # A bad continuation cursor must never replace a good snapshot with partial data.
    yield from range(1, 101)
    raise CatalogError("Catalog exceeded the page limit")


def hetzner(p: Profile, client: httpx.Client) -> Iterator[ServerType]:
    for _, row in hetzner_regions(p, client, {p.location}):
        yield row


def hetzner_regions(p: Profile, client: httpx.Client, regions: set[str]):
    """The API returns all regional prices and availability for each SKU in one response."""
    headers = _auth(p.secret("token"))
    pricing = _get(client, "https://api.hetzner.cloud/v1/pricing", headers=headers).json()["pricing"]
    currency = pricing["currency"]
    ipv4 = {p["location"]: p for ip in pricing.get("primary_ips", []) if ip.get("type") == "ipv4"
            for p in ip.get("prices", [])}
    for page in _pages():
        doc = _get(
            client,
            "https://api.hetzner.cloud/v1/server_types",
            headers=headers,
            params={"page": page, "per_page": 50},
        ).json()
        for row in doc["server_types"]:
            locations = {v["name"]: v for v in row.get("locations", [])}
            prices = {v["location"]: v for v in row.get("prices", [])}
            for location in sorted(regions.intersection(locations or prices)):
                loc = locations.get(location, {})
                price = prices.get(location, {})
                yield location, ServerType(
                    sku=row["name"],
                    name=row["name"],
                    vcpus=row["cores"],
                    ram_mib=round(row["memory"] * 1024),
                    disk_gb=row["disk"],
                    enabled=loc.get("available"),
                    architecture=row.get("architecture"),
                    currency=currency,
                    hourly_net=price.get("price_hourly", {}).get("net"),
                    monthly_net=price.get("price_monthly", {}).get("net"),
                    ipv4_hourly_net=ipv4.get(location, {}).get("price_hourly", {}).get("net"),
                    ipv4_monthly_net=ipv4.get(location, {}).get("price_monthly", {}).get("net"),
                )
        if not doc["meta"]["pagination"]["next_page"]:
            return


def aws_client(p: Profile, service: str):
    import boto3
    from botocore.config import Config

    return boto3.client(
        service,
        region_name=p.location,
        aws_access_key_id=p.secret("access_key_id"),
        aws_secret_access_key=p.secret("secret_access_key"),
        aws_session_token=p.secret("session_token") if "session_token" in p.credentials else None,
        config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2}),
    )


def aws(p: Profile, client: httpx.Client) -> Iterator[ServerType]:
    ec2 = aws_client(p, "ec2")
    for page in ec2.get_paginator("describe_instance_types").paginate():
        for row in page["InstanceTypes"]:
            gpus = row.get("GpuInfo", {}).get("Gpus", [])
            yield ServerType(
                sku=row["InstanceType"],
                name=row["InstanceType"],
                vcpus=row["VCpuInfo"]["DefaultVCpus"],
                ram_mib=row["MemoryInfo"]["SizeInMiB"],
                disk_gb=row.get("InstanceStorageInfo", {}).get("TotalSizeInGB"),
                gpu_count=sum(g["Count"] for g in gpus),
                gpu_model=", ".join(g["Name"] for g in gpus) or None,
            )


def _identifier(p: Profile, key: str) -> str:
    value = p.secret(key)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise ValueError("Invalid cloud identifier")
    return value


def _oauth(p: Profile, client: httpx.Client, url: str, **extra: str) -> dict[str, str]:
    if "token" in p.credentials:
        return _auth(p.secret("token"))
    data = {
        "grant_type": "client_credentials",
        "client_id": p.secret("client_id"),
        "client_secret": p.secret("client_secret"),
        **extra,
    }
    return _auth(client.post(url, data=data).raise_for_status().json()["access_token"])


def ovh(p: Profile, client: httpx.Client) -> Iterator[ServerType]:
    headers = _oauth(p, client, "https://www.ovh.com/auth/oauth2/token", scope="all")
    project = _identifier(p, "cloud_project")
    url = f"https://api.eu.ovhcloud.com/v2/publicCloud/project/{project}/reference/instance/flavor"
    for _ in _pages():
        response = _get(client, url, params={"region": p.location}, headers=headers)
        for row in response.json():
            if row["location"]["region"].lower() == p.location.lower():
                yield ServerType(
                    sku=row["id"],
                    name=row["name"],
                    vcpus=row["vcpus"],
                    ram_mib=row["ram"],
                    disk_gb=row["disk"],
                    gpu_count=row.get("gpus"),
                    enabled=row["location"]["regionActivated"],
                )
        cursor = response.headers.get("X-Pagination-Cursor-Next")
        if not cursor:
            return
        headers["X-Pagination-Cursor"] = cursor


def azure_connection(p: Profile, client: httpx.Client):
    tenant = _identifier(p, "tenant_id")
    subscription = _identifier(p, "subscription_id")
    headers = _oauth(
        p,
        client,
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        scope="https://management.azure.com/.default",
    )
    return f"https://management.azure.com/subscriptions/{subscription}", headers


def azure(p: Profile, client: httpx.Client) -> Iterator[ServerType]:
    base, headers = azure_connection(p, client)
    url = base + "/providers/Microsoft.Compute/skus"
    params = {"api-version": "2021-07-01", "$filter": f"location eq '{p.location}'"}
    for _ in _pages():
        if not url.startswith("https://management.azure.com/"):
            raise CatalogError("Unexpected Azure continuation host")
        doc = _get(client, url, headers=headers, **({"params": params} if params else {})).json()
        for row in doc["value"]:
            if row["resourceType"] != "virtualMachines" or p.location.lower() not in [
                loc.lower() for loc in row["locations"]
            ]:
                continue
            caps = {cap["name"]: cap["value"] for cap in row["capabilities"]}
            blocked = any(
                r["type"] == "Location" and p.location.lower() in [v.lower() for v in r.get("values", [])]
                for r in row.get("restrictions", [])
            )
            yield ServerType(
                sku=row["name"],
                name=row["name"],
                vcpus=caps["vCPUs"],
                ram_mib=round(float(caps["MemoryGB"]) * 1024),
                gpu_count=caps.get("GPUs"),
                enabled=False if blocked else None,
            )
        url, params = doc.get("nextLink"), {}
        if not url:
            return


def google_headers(p: Profile) -> dict[str, str]:
    if "token" in p.credentials:
        token = p.secret("token")
    else:
        from google.auth.transport.requests import Request
        from google.oauth2.service_account import Credentials

        info = {k: p.secret(k) for k in ("client_email", "private_key")}
        info["token_uri"] = "https://oauth2.googleapis.com/token"
        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/compute.readonly"]
        )
        creds.refresh(Request())
        token = creds.token
    return _auth(token)


def gcp(p: Profile, client: httpx.Client) -> Iterator[ServerType]:
    project = _identifier(p, "cloud_project")
    headers = google_headers(p)
    url = f"https://compute.googleapis.com/compute/v1/projects/{project}/zones/{p.location}/machineTypes"
    params = {}
    for _ in _pages():
        doc = _get(client, url, params=params, headers=headers).json()
        for row in doc.get("items", []):
            devices = row.get("accelerators", [])
            yield ServerType(
                sku=row["name"],
                name=row["name"],
                vcpus=row["guestCpus"],
                ram_mib=row["memoryMb"],
                gpu_count=sum(g["guestAcceleratorCount"] for g in devices),
                gpu_model=", ".join(g["guestAcceleratorType"] for g in devices) or None,
                enabled=False if row.get("deprecated", {}).get("state") else None,
            )
        if not doc.get("nextPageToken"):
            return
        params["pageToken"] = doc["nextPageToken"]


ADAPTERS: dict[str, CatalogAdapter] = {
    "hetzner": hetzner,
    "aws": aws,
    "ovh": ovh,
    "azure": azure,
    "gcp": gcp,
}


def fetch_types(profile: Profile) -> list[ServerType]:
    try:
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            rows = list(ADAPTERS[profile.provider](profile, client))
        if not rows or len({row.sku for row in rows}) != len(rows):
            raise CatalogError("Empty or ambiguous catalog. Check the region and account.")
        return sorted(rows, key=lambda row: row.sku)
    except CatalogError:
        raise
    except (
        httpx.HTTPError,
        BotoCoreError,
        ClientError,
        GoogleAuthError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        # Never pass provider bodies, credential validation errors or signed URLs to Core.
        raise CatalogError(
            f"{profile.provider} catalog failed. Check credentials, location and permissions."
        ) from None
