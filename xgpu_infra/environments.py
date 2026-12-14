"""Project environment definitions consume immutable copies of provider sizing data."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from xgpu_infra.catalog import Profile, ServerType, fetch_types, profiles
from xgpu_infra.domain import AllocationConflict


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
    revision: int = Field(default=0, ge=0)


class CatalogStore(Protocol):
    def save_catalog(self, pid: int, profile: str, data: dict) -> None: ...
    def catalogs(self, pid: int) -> dict[str, dict]: ...
    def clear_catalog(self, pid: int, profile: str) -> None: ...
    def environments(self, pid: int) -> list[dict]: ...
    def save_environment(self, pid: int, name: str, revision: int, data: dict) -> None: ...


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

    def save_catalog(self, pid: int, profile: str, data: dict) -> None:
        self._execute(
            """INSERT INTO cloud_catalogs(project_id,profile,snapshot) VALUES (?,?,?)
               ON CONFLICT(project_id,profile) DO UPDATE SET snapshot=excluded.snapshot""",
            (pid, profile, json.dumps(data)),
        )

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
        payload = json.dumps(data)
        if revision == 0:
            rows = self._execute(
                """INSERT INTO environments(project_id,name,revision,definition) VALUES (?,?,1,?)
                   ON CONFLICT(project_id,name) DO NOTHING RETURNING revision""",
                (pid, name, payload),
            )
        else:
            rows = self._execute(
                """UPDATE environments SET revision=revision+1, definition=?
                   WHERE project_id=? AND name=? AND revision=? RETURNING revision""",
                (payload, pid, name, revision),
            )
        if not rows:
            raise AllocationConflict("Environment changed or already exists. Refresh and retry.")


def _identity(p: Profile) -> dict:
    return {"profile": p.name, "provider": p.provider, "location": p.location}


def _regions(pid: int) -> dict[str, Profile]:
    # Only an operator may grant additional regions. '@' cannot occur in profile names.
    result = profiles(pid)
    for source in list(result.values()):
        for location in source.allowed_locations:
            if location != source.location:
                result[f"{source.name}@{location}"] = source.model_copy(update={"location": location})
    return result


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

    def _snapshots(self, pid: int):
        saved = self.store.catalogs(pid)
        for key, profile in _regions(pid).items():
            meta = {**_identity(profile), "profile": key}
            snapshot = saved.get(key, {})
            if any(snapshot.get(k) != v for k, v in meta.items()):
                snapshot = {}
            rows = snapshot.get("types", [])
            yield {
                **meta, "refreshed_at": snapshot.get("refreshed_at"), "type_count": len(rows),
                "status": "Cached" if rows else "Ready to connect",
            }, rows

    def accounts(self, pid: int) -> list[dict]:
        return [meta for meta, _ in self._snapshots(pid)]

    def disconnect(self, pid: int, name: str) -> dict:
        if name not in _regions(pid):
            raise ValueError("No matching cloud profile in this project")
        self.store.clear_catalog(pid, name)
        return {"profile": name, "status": "Disconnected"}

    def refresh(self, pid: int, name: str) -> dict:
        profile = _regions(pid).get(name)
        if not profile:
            raise ValueError("No matching cloud profile in this project")
        rows = [item.model_dump(mode="json") for item in fetch_types(profile)]
        meta = {**_identity(profile), "profile": name, "refreshed_at": datetime.now(UTC).isoformat()}
        self.store.save_catalog(pid, name, {**meta, "types": rows})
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
                        "availability": {None: "Unknown", False: "Restricted", True: "Listed"}[
                            row["enabled"]
                        ],
                    }
                )
        return result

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

    def save(self, pid: int, spec: Environment) -> dict[str, Any]:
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
        definition = {
            **spec.model_dump(),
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
        self.store.save_environment(pid, spec.name, spec.revision, definition)
        return definition
