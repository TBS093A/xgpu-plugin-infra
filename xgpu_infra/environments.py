"""Project environment definitions consume immutable copies of provider sizing data."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from xgpu_infra.capacity import inspect_account
from xgpu_infra.catalog import Profile, ServerType, fetch_types, profiles
from xgpu_infra.comparison import Comparison
from xgpu_infra.designer import Design, check_worker_subnet
from xgpu_infra.domain import AllocationConflict
from xgpu_infra.group_profiles import GROUP_BASE
from xgpu_infra.vault import Vault


class WorkerPool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slot: int = Field(ge=1, le=5)
    sku: str = Field(min_length=1, max_length=80)
    count: int = Field(ge=1, le=199)
    consumer: Literal["core", "harness", "artex"] = "core"


class Environment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    profile: str
    sku: str
    count: int = Field(ge=1, le=1000)
    image: str = Field(min_length=1, max_length=256)
    consumer: Literal["unassigned", "core", "harness", "artex"] = "unassigned"
    kind: Literal["vps", "kubespray"] = "vps"
    control_plane_sku: str = ""
    control_plane_count: int = 0
    design: Design | None = None
    extra_pools: list[WorkerPool] = Field(default_factory=list, max_length=5)
    revision: int = Field(default=0, ge=0)


HOURS = 730
CATALOG_SECONDS = 300
RATE_SECONDS = 3600


def expired(stamp: str | None, seconds: int) -> bool:
    if not stamp:
        return True
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(stamp)).total_seconds() >= seconds
    except (ValueError, TypeError):
        return True


def freshness(as_of: str, interval: int) -> str:
    return "Stale" if expired(as_of, interval * 2) else "Current"


def quote(currency: str, hourly: str, market: str, as_of: str) -> dict:
    return {"currency": currency, "hourly_net": hourly, "monthly_net": format(Decimal(hourly) * HOURS, "f"),
            "rate_market": market, "rate_as_of": as_of}


class CatalogStore(Protocol):
    def credentials(self, pid: int) -> list[tuple[str, int, str]]: ...
    def write_credentials(self, pid: int, name: str, revision: int, encrypted: str) -> bool: ...
    def active_catalogs(self) -> list[tuple[int, str, dict]]: ...
    def update_snapshot(self, pid: int, name: str, old: dict, new: dict) -> None: ...
    def save_rates(self, provider: str, market: str, data: dict) -> None: ...
    def rates(self, provider: str = "", market: str = "") -> list[tuple[str, str, dict]]: ...
    def save_catalog(self, pid: int, profile: str, data: dict) -> None: ...
    def catalogs(self, pid: int) -> dict[str, dict]: ...
    def clear_catalog(self, pid: int, profile: str) -> None: ...
    def environments(self, pid: int) -> list[dict]: ...
    def save_environment(self, pid: int, name: str, revision: int, data: dict) -> None: ...


RATE_DDL = """CREATE TABLE IF NOT EXISTS public_rates (
    provider TEXT NOT NULL, market TEXT NOT NULL, snapshot TEXT NOT NULL,
    PRIMARY KEY(provider, market))"""


CLOUD_DDL = (
    """CREATE TABLE IF NOT EXISTS cloud_catalogs (
        project_id INTEGER NOT NULL, profile TEXT NOT NULL, snapshot TEXT NOT NULL,
        PRIMARY KEY(project_id, profile))""",
    """CREATE TABLE IF NOT EXISTS environments (
        project_id INTEGER NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL CHECK (revision > 0),
        definition TEXT NOT NULL, PRIMARY KEY(project_id, name))""",
)


class SqlCatalogStore:
    """Uses the inventory adapter's connection and parameter binding for both engines."""

    def _execute(self, query: str, params: tuple = ()) -> list[tuple]:
        raise NotImplementedError

    def credentials(self, pid: int) -> list[tuple[str, int, str]]:
        return self._execute("SELECT name,revision,encrypted FROM cloud_credentials WHERE project_id=?", (pid,))

    def write_credentials(self, pid: int, name: str, revision: int, encrypted: str) -> bool:
        if revision == 0:
            return bool(self._execute(
                """INSERT INTO cloud_credentials(project_id,name,revision,encrypted)
                   VALUES (?,?,1,?) ON CONFLICT(project_id,name) DO NOTHING RETURNING revision""",
                (pid, name, encrypted)))
        return bool(self._execute(
            """UPDATE cloud_credentials SET encrypted=?, revision=revision+1
               WHERE project_id=? AND name=? AND revision=? RETURNING revision""",
            (encrypted, pid, name, revision)))

    def save_rates(self, provider: str, market: str, data: dict) -> None:
        self._execute(
            """INSERT INTO public_rates(provider,market,snapshot) VALUES (?,?,?)
               ON CONFLICT(provider,market) DO UPDATE SET snapshot=excluded.snapshot""",
            (provider, market, json.dumps(data)),
        )

    def rates(self, provider: str = "", market: str = "") -> list[tuple[str, str, dict]]:
        rows = self._execute(
            """SELECT provider,market,snapshot FROM public_rates
               WHERE (?='' OR provider=?) AND (?='' OR market=?) ORDER BY provider,market""",
            (provider, provider, market, market),
        )
        return [(p, m, json.loads(data)) for p, m, data in rows]

    def save_catalog(self, pid: int, profile: str, data: dict) -> None:
        self._execute(
            """INSERT INTO cloud_catalogs(project_id,profile,snapshot) VALUES (?,?,?)
               ON CONFLICT(project_id,profile) DO UPDATE SET snapshot=excluded.snapshot""",
            (pid, profile, json.dumps(data)),
        )

    def active_catalogs(self) -> list[tuple[int, str, dict]]:
        return [(pid, name, json.loads(snapshot)) for pid, name, snapshot in self._execute(
            "SELECT project_id,profile,snapshot FROM cloud_catalogs")]

    def update_snapshot(self, pid: int, name: str, old: dict, new: dict) -> None:
        # Never resurrect a cleared connection or overwrite a more recent manual refresh.
        self._execute("UPDATE cloud_catalogs SET snapshot=? WHERE project_id=? AND profile=? AND snapshot=?",
                      (json.dumps(new), pid, name, json.dumps(old)))

    def clear_catalog(self, pid: int, profile: str) -> None:
        self._execute("DELETE FROM cloud_catalogs WHERE project_id=? AND profile=?", (pid, profile))

    def catalogs(self, pid: int) -> dict[str, dict]:
        return {
            key: json.loads(data)
            for key, data in self._execute(
                "SELECT profile,snapshot FROM cloud_catalogs WHERE project_id=? ORDER BY profile", (pid,)
            )
        }

    def environments(self, pid: int) -> list[dict]:
        return [
            json.loads(data)
            for (data,) in self._execute(
                "SELECT definition FROM environments WHERE project_id=? ORDER BY name", (pid,)
            )
        ]

    def save_environment(self, pid: int, name: str, revision: int, data: dict) -> None:
        save_definition(self._execute, pid, name, revision, data)


def save_definition(execute, pid, name, revision, data):
    payload = json.dumps(data)
    if revision == 0:
        rows = execute(
            """INSERT INTO environments(project_id,name,revision,definition) VALUES (?,?,1,?)
               ON CONFLICT(project_id,name) DO NOTHING RETURNING revision""",
            (pid, name, payload),
        )
    else:
        rows = execute(
            """UPDATE environments SET revision=revision+1, definition=?
               WHERE project_id=? AND name=? AND revision=? RETURNING revision""",
            (payload, pid, name, revision),
        )
    if not rows:
        raise AllocationConflict("Environment changed or already exists. Refresh and retry.")


def _identity(p: Profile) -> dict:
    return {"profile": p.name, "provider": p.provider, "location": p.location}


def _regions(pid: int, vault: Vault) -> dict[str, tuple[int, Profile]]:
    # Only an operator may grant additional regions. '@' cannot occur in profile names.
    result = profiles(pid)
    for source in list(result.values()):
        for location in source.allowed_locations:
            if location != source.location:
                result[f"{source.name}@{location}"] = source.model_copy(update={"location": location})
    return {**{k: (0, v) for k, v in result.items()}, **vault.records(pid)}


def estimate(pools: list[dict]) -> dict:
    currencies = {p["type"].get("currency") for p in pools}
    if len(currencies) != 1 or None in currencies:
        return {}
    totals = {"currency": currencies.pop()}
    for key in ("hourly_net", "monthly_net"):
        if all(p["type"].get(key) is not None for p in pools):
            amount = sum(Decimal(p["type"][key]) * p["count"] for p in pools)
            totals[key] = format(amount, "f")
    return totals


class ProjectCloud:
    def __init__(self, store: CatalogStore):
        self.store = store
        self.vault = Vault(store)

    def _snapshots(self, pid: int):
        saved = self.store.catalogs(pid)
        for key, (revision, profile) in _regions(pid, self.vault).items():
            meta = {**_identity(profile), "profile": key}
            if revision:
                meta["credential_revision"] = revision
            snapshot = saved.get(key, {})
            if snapshot.get("credential_revision", 0) != revision:
                snapshot = {}
            if any(snapshot.get(k) != v for k, v in meta.items()):
                snapshot = {}
            rows = snapshot.get("types", [])
            yield {
                "scope": "group" if revision >= GROUP_BASE else "project" if revision else "operator",
                **meta, "refreshed_at": snapshot.get("refreshed_at"), "type_count": len(rows),
                "status": freshness(snapshot.get("refreshed_at"), CATALOG_SECONDS) if rows else ("Queued" if snapshot.get("queued") else "Ready to connect"),
            }, rows

    def accounts(self, pid: int) -> list[dict]:
        return [meta for meta, _ in self._snapshots(pid)]

    def disconnect(self, pid: int, name: str) -> dict:
        if name not in _regions(pid, self.vault):
            raise ValueError("No matching cloud profile in this project")
        self.store.clear_catalog(pid, name)
        return {"profile": name, "status": "Disconnected"}

    def _public(self):
        for provider, market, snap in self.store.rates():
            status = freshness(snap["as_of"], RATE_SECONDS)
            for sku, price in snap["prices"].items():
                yield {"key": f"{provider}/{market}/{sku}", "freshness": status, "provider": provider, "sku": sku,
                       **snap.get("sizing", {}).get(sku, {}),
                       **quote(snap["currency"], price, market, snap["as_of"])}

    def offers(self, **filters) -> dict:
        return Comparison.model_validate(filters).page(self._public(), size=100)

    def compare(self, pid: int, data: dict) -> dict:
        return Comparison.model_validate(data).page(self.types(pid))

    def account_info(self, pid: int, data: dict, limits: bool) -> dict:
        name = data.get("profile")
        if not name:
            return {"items": [], "total": 0}
        _, profile = _regions(pid, self.vault).get(name, (0, None))
        if not profile:
            raise ValueError("No matching cloud profile in this project")
        rows = inspect_account(profile, limits, str(data.get("search", "")))["items"]
        offset = int(data.get("offset") or 0)
        if offset < 0:
            raise ValueError("Invalid offset")
        return {"items": rows[offset:offset+100], "total": len(rows),
                "next_offset": offset + 100 if len(rows) > offset + 100 else None}

    def refresh(self, pid: int, name: str, previous: dict | None = None) -> dict:
        revision, profile = _regions(pid, self.vault).get(name, (0, None))
        if not profile:
            raise ValueError("No matching cloud profile in this project")
        return self.store_types(pid, name, revision, profile, fetch_types(profile), previous)

    def store_types(self, pid, name, revision, profile, items, previous=None):
        rows = [item.model_dump(mode="json") for item in items]
        market = (profile.ovh_markets.get(profile.location) if profile.provider == "ovh" else profile.location)
        if market and profile.provider in ("aws", "azure", "ovh"):
            for _, _, snap in self.store.rates(profile.provider, market):
                for row in rows:
                    sku = row["name"].lower() if profile.provider == "ovh" else row["sku"]
                    if price := snap["prices"].get(sku):
                        row.update(quote(snap["currency"], price, market, snap["as_of"]))
        meta = {**_identity(profile), "profile": name, "refreshed_at": datetime.now(UTC).isoformat()}
        if profile.provider == "ovh" and market:
            meta["billing_market"] = market
        if revision:
            meta["credential_revision"] = revision
        if previous is None:
            self.store.save_catalog(pid, name, {**meta, "types": rows})
        else:
            self.store.update_snapshot(pid, name, previous, {**meta, "types": rows})
        return {**meta, "type_count": len(rows)}

    def types(self, pid: int, profile: str = "", search: str = "") -> list[dict]:
        result = []
        for meta, rows in self._snapshots(pid):
            if profile and meta["profile"] != profile:
                continue
            for row in rows:
                if search.lower() not in f"{row['name']} {row['sku']} {row['gpu_model'] or ''}".lower():
                    continue
                result.append(
                    {
                        **meta,
                        **row,
                        "key": f"{meta['profile']}/{row['sku']}",
                        "freshness": ("Stale" if meta["status"] == "Stale" or (
                            row.get("rate_as_of") and expired(row["rate_as_of"], RATE_SECONDS * 2)
                        ) else "Current"),
                        "availability": "Stale" if meta["status"] == "Stale" else {None: "Unknown", False: "Restricted", True: "Available" if meta["provider"] == "hetzner" else "Listed"}[
                            row["enabled"]
                        ],
                    }
                )
        return result

    def environments(self, pid: int) -> list[dict]:
        # Preserve the approved definition and compare it with current quotes on read.
        current = {(r["profile"], r["provider"], r["location"], r["sku"]): r for r in self.types(pid)}
        definitions = self.store.environments(pid)
        for env in definitions:
            pools = []
            for pool in env["pools"]:
                key = (env["profile"], env["provider"], env["location"], pool["type"]["sku"])
                row = current.get(key)
                if not row or row["freshness"] != "Current" or row.get("monthly_net") is None:
                    break
                pools.append({"count": pool["count"], "type": row})
            else:
                totals = estimate(pools)
                if totals.get("monthly_net") is not None:
                    env["current_monthly"] = totals["monthly_net"] + " " + totals["currency"]
                    if env["provider"] == "hetzner":
                        env["current_ipv4_monthly_net"] = pools[0]["type"].get("ipv4_monthly_net")
                        env["current_compute_net"] = totals["monthly_net"]
                        env["current_currency"] = totals["currency"]
                    env["checked_at"] = pools[0]["type"].get("rate_as_of") or pools[0]["type"]["refreshed_at"]
        return definitions

    def costs(self, pid: int) -> list[dict]:
        grouped = {}
        for env in self.store.environments(pid):
            price = env.get("monthly_net")
            currency = env.get("currency") if price is not None else None
            row = grouped.setdefault(currency, {
                "currency": currency or "Unpriced", "environments": 0, "nodes": 0, "monthly_net": None,
            })
            row["environments"] += 1
            row["nodes"] += env["nodes"]
            if price is not None:
                row["monthly_net"] = format(Decimal(row["monthly_net"] or "0") + Decimal(price), "f")
        return list(grouped.values())

    def definition(self, pid: int, spec: Environment) -> dict[str, Any]:
        snapshot = next(
            ((meta, items) for meta, items in self._snapshots(pid) if meta["profile"] == spec.profile), None
        )
        if not snapshot:
            raise ValueError("No matching cloud profile in this project")
        meta, rows = snapshot
        types = {row["sku"]: ServerType.model_validate(row) for row in rows}

        def pool(role: str, sku: str, count: int):
            if sku not in types or types[sku].enabled is False:
                raise ValueError("Select an unrestricted SKU from this profile's catalog")
            return {"role": role, "count": count, "type": types[sku].model_dump(mode="json")}

        if spec.kind == "vps":
            if spec.control_plane_count or spec.control_plane_sku:
                raise ValueError("VPS definitions cannot include control plane nodes")
            pools = [pool("vps", spec.sku, spec.count)]
        else:
            if spec.control_plane_count not in (1, 3, 5):
                raise ValueError("Choose 1, 3 or 5 control plane nodes")
            pools = [
                pool("control_plane", spec.control_plane_sku, spec.control_plane_count),
                pool("worker", spec.sku, spec.count),
            ]
        if spec.extra_pools:
            if spec.kind != "kubespray" or not spec.design:
                raise ValueError("Additional pools require a Designer cluster")
            if len({p.slot for p in spec.extra_pools}) != len(spec.extra_pools):
                raise ValueError("Worker pool numbers must be unique")
            for item in sorted(spec.extra_pools, key=lambda p: p.slot):
                pools.append({**pool("worker", item.sku, item.count), "slot": item.slot, "consumer": item.consumer})
        if spec.design:
            spec.design.check(meta["provider"], spec.kind, spec.count + sum(p.count for p in spec.extra_pools),
                              spec.control_plane_count)
            if meta["provider"] == "hetzner" and spec.extra_pools:
                check_worker_subnet(spec.design, spec.extra_pools)
        definition = {
            **spec.model_dump(exclude_none=True, exclude=set() if spec.extra_pools else {"extra_pools"}),
            "provider": meta["provider"],
            "location": meta["location"],
            "catalog_at": meta["refreshed_at"],
            "pools": pools,
            **estimate(pools),
            "project_id": pid,
            "state_key": f"projects/{pid}/environments/{spec.name}/terraform.tfstate",
            "revision": spec.revision + 1,
            "nodes": sum(p["count"] for p in pools),
            "vcpus": sum(p["count"] * p["type"]["vcpus"] for p in pools),
            "ram_mib": sum(p["count"] * p["type"]["ram_mib"] for p in pools),
        }
        return definition

    def save(self, pid: int, spec: Environment) -> dict[str, Any]:
        definition = self.definition(pid, spec)
        self.store.save_environment(pid, spec.name, spec.revision, definition)
        return definition
