"""Ports and Adapters for xgpu-infra (Core API sync & durable local-lab store, ADR A05)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any, Protocol

import httpx

from xgpu_infra.domain import (
    AllocationConflict,
    Consumer,
    Machine,
    ManagementMode,
    Site,
)
from xgpu_infra.environments import CLOUD_DDL, RATE_DDL, CatalogStore, SqlCatalogStore
from xgpu_infra.vault import VAULT_DDL


@dataclass(frozen=True)
class CoreImportResult:
    created: bool
    server_id: int
    management_mode: str
    agent_token_issued: bool = False
    lifecycle: str | None = None


class CoreInventoryPort(Protocol):
    """Versioned Core API boundary — xgpu-infra NEVER writes directly to Core PG tables (ADR A05)."""

    def import_host(self, machine: Machine) -> CoreImportResult: ...


class CoreUnavailable(RuntimeError):
    pass


class HttpCoreInventoryAdapter:
    """Calls XGPU Core ``POST /compute/v1/import-host`` using a scoped service-account token."""

    def __init__(self, core_base_url: str, bearer_token: str, timeout_seconds: float = 10.0) -> None:
        self.core_base_url = core_base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.timeout_seconds = timeout_seconds

    def import_host(self, machine: Machine) -> CoreImportResult:
        if not self.core_base_url or not self.bearer_token:
            raise CoreUnavailable("Core inventory sync is not configured")
        resp = httpx.post(
            f"{self.core_base_url}/compute/v1/import-host",
            json=machine.to_core_import_payload(),
            headers={"Authorization": f"Bearer {self.bearer_token}"},
            timeout=self.timeout_seconds,
        )
        resp.raise_for_status()
        body = resp.json()
        return CoreImportResult(
            created=bool(body["created"]),
            server_id=int(body["server"]["id"]),
            management_mode=str(body["server"]["management_mode"]),
            agent_token_issued=body.get("agent_token") is not None,
            lifecycle=body["server"].get("lifecycle_state"),
        )


class FakeCoreInventoryAdapter:
    """Deterministic in-memory Core API stub for unit/contract testing."""

    def __init__(self) -> None:
        self._by_uid: dict[str, dict[str, Any]] = {}
        self._next_id = 1
        self.calls: list[dict[str, Any]] = []

    def import_host(self, machine: Machine) -> CoreImportResult:
        payload = machine.to_core_import_payload()
        self.calls.append(payload)
        existing = self._by_uid.get(machine.external_uid)
        if existing is None:
            sid = self._next_id
            self._next_id += 1
            self._by_uid[machine.external_uid] = {"id": sid, **payload}
            return CoreImportResult(
                created=True,
                server_id=sid,
                management_mode=machine.management_mode.value,
                agent_token_issued=machine.management_mode != ManagementMode.OBSERVE_ONLY,
            )
        sid = existing["id"]
        self._by_uid[machine.external_uid] = {"id": sid, **payload}
        return CoreImportResult(
            created=False,
            server_id=sid,
            management_mode=machine.management_mode.value,
            agent_token_issued=False,
            lifecycle="CORDONED" if machine.management_mode == ManagementMode.OBSERVE_ONLY else "SCHEDULABLE",
        )


# Shared by PostgreSQL migration 2 and the SQLite upgrade path.
ALLOCATION_DDL = (
    """ALTER TABLE machines ADD COLUMN consumer TEXT NOT NULL DEFAULT 'unassigned'
       CHECK (consumer IN ('unassigned', 'core', 'harness', 'artex'))""",
    "ALTER TABLE machines ADD COLUMN core_sync_started BOOLEAN NOT NULL DEFAULT FALSE",
    "UPDATE machines SET consumer = 'core', core_sync_started = TRUE WHERE core_server_id IS NOT NULL",
    "CREATE INDEX machines_consumer ON machines(consumer, owner_project_id)",
)


class InventoryStore(CatalogStore, Protocol):
    def machine_lock(self, uid: str) -> AbstractContextManager: ...
    def set_consumer(self, machine: Machine, target: Consumer) -> None: ...
    def begin_sync(self, machine: Machine) -> None: ...
    def finish_sync(self, machine: Machine, server_id: int, now: datetime) -> None: ...
    def ensure_site(self, name: str) -> None: ...
    def upsert_site(self, site: Site) -> Site: ...
    def list_sites(self) -> list[Site]: ...
    def get_machine(self, external_uid: str) -> Machine | None: ...
    def save_machine(self, machine: Machine) -> Machine: ...
    def delete_machine(self, external_uid: str) -> bool: ...
    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[Machine]: ...


def _timestamp(value: str | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class SqlInventoryStore(SqlCatalogStore):
    """Shared parameterized inventory queries. Identifiers are static."""

    def _execute(self, query: str, params: tuple = ()) -> list[tuple]:
        raise NotImplementedError

    def ensure_site(self, name: str) -> None:
        site = Site(name=name)
        self._execute(
            """INSERT INTO sites (name, location, region, description, created_at)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO NOTHING""",
            (name, site.location, site.region, site.description, site.created_at.isoformat()),
        )

    def upsert_site(self, site: Site) -> Site:
        rows = self._execute(
            """
            INSERT INTO sites (name, location, region, description, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                location = excluded.location,
                region = excluded.region,
                description = excluded.description
            RETURNING created_at
            """,
            (site.name, site.location, site.region, site.description, site.created_at.isoformat()),
        )
        return replace(site, created_at=_timestamp(rows[0][0]))

    def list_sites(self) -> list[Site]:
        rows = self._execute(
            "SELECT name, location, region, description, created_at FROM sites ORDER BY name"
        )
        return [
            Site(
                name=r[0],
                location=r[1],
                region=r[2],
                description=r[3],
                created_at=_timestamp(r[4]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_machine(r: tuple[Any, ...]) -> Machine:
        return Machine(
            external_uid=r[0],
            name=r[1],
            site=r[2],
            owner_project_id=r[3],
            pool_id=r[4],
            management_mode=ManagementMode(r[5]),
            resource_version=int(r[6]),
            online=bool(r[7]),
            address=r[8],
            gpu=tuple(_json(r[9])),
            cpu=_json(r[10]) if r[10] else None,
            ram=r[11],
            labels=_json(r[12]),
            core_server_id=r[13],
            consumer=Consumer(r[16]),
            core_sync_started=bool(r[17]),
            last_observed_at=_timestamp(r[14]),
            last_synced_at=_timestamp(r[15]) if r[15] else None,
        )

    def get_machine(self, external_uid: str) -> Machine | None:
        row = self._execute(
            """
            SELECT external_uid, name, site, owner_project_id, pool_id, management_mode,
                   resource_version, online, address, gpu_json, cpu_json, ram, labels_json,
                   core_server_id, last_observed_at, last_synced_at, consumer, core_sync_started
            FROM machines WHERE external_uid = ?
            """,
            (external_uid,),
        )
        return self._row_to_machine(row[0]) if row else None

    def _checked_update(self, query: str, machine: Machine, *values: Any) -> None:
        rows = self._execute(
            query + " WHERE external_uid = ? AND resource_version = ? AND consumer = ? RETURNING external_uid",
            (*values, machine.external_uid, machine.resource_version, machine.consumer.value),
        )
        if not rows:
            raise AllocationConflict("Inventory changed. Refresh the machine before retrying.")

    def set_consumer(self, machine: Machine, target: Consumer) -> None:
        self._checked_update(
            "UPDATE machines SET consumer = ?, core_sync_started = FALSE, resource_version = resource_version + 1",
            machine, target.value,
        )

    def begin_sync(self, machine: Machine) -> None:
        self._checked_update(
            "UPDATE machines SET core_sync_started = TRUE, resource_version = resource_version + 1",
            machine,
        )

    def finish_sync(self, machine: Machine, server_id: int, now: datetime) -> None:
        self._checked_update(
            "UPDATE machines SET core_server_id = ?, last_synced_at = ?",
            replace(machine, resource_version=machine.resource_version + 1), server_id, now.isoformat(),
        )

    def save_machine(self, machine: Machine) -> Machine:
        rows = self._execute(
            """
            INSERT INTO machines (
                external_uid, name, site, owner_project_id, pool_id, management_mode,
                resource_version, online, address, gpu_json, cpu_json, ram, labels_json,
                core_server_id, last_observed_at, last_synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(external_uid) DO UPDATE SET
                name = excluded.name,
                site = excluded.site,
                owner_project_id = excluded.owner_project_id,
                pool_id = excluded.pool_id,
                management_mode = excluded.management_mode,
                resource_version = excluded.resource_version,
                online = excluded.online,
                address = excluded.address,
                gpu_json = excluded.gpu_json,
                cpu_json = excluded.cpu_json,
                ram = excluded.ram,
                labels_json = excluded.labels_json,
                last_observed_at = excluded.last_observed_at
            WHERE machines.resource_version = excluded.resource_version - 1
              AND machines.consumer = ?
            RETURNING external_uid
            """,
            (
                machine.external_uid,
                machine.name,
                machine.site,
                machine.owner_project_id,
                machine.pool_id,
                machine.management_mode.value,
                machine.resource_version,
                machine.online,
                machine.address,
                json.dumps(list(machine.gpu)),
                json.dumps(machine.cpu) if machine.cpu is not None else None,
                machine.ram,
                json.dumps(machine.labels),
                machine.core_server_id,
                machine.last_observed_at.isoformat(),
                machine.last_synced_at.isoformat() if machine.last_synced_at else None,
                machine.consumer.value,
            ),
        )
        if not rows:
            raise AllocationConflict("Machine changed during import")
        return replace(machine)

    def delete_machine(self, external_uid: str) -> bool:
        cur = self._execute("DELETE FROM machines WHERE external_uid = ? AND consumer = 'unassigned' RETURNING external_uid", (external_uid,))
        return bool(cur)

    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[Machine]:
        clauses: list[str] = []
        params: list[Any] = []
        if site is not None:
            clauses.append("site = ?")
            params.append(site)
        if project_id is not None:
            clauses.append("owner_project_id = ?")
            params.append(project_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._execute(
            f"""
            SELECT external_uid, name, site, owner_project_id, pool_id, management_mode,
                   resource_version, online, address, gpu_json, cpu_json, ram, labels_json,
                   core_server_id, last_observed_at, last_synced_at, consumer, core_sync_started
            FROM machines {where} ORDER BY external_uid
            """,
            tuple(params),
        )
        return [self._row_to_machine(r) for r in rows]


class SqliteInventoryStore(SqlInventoryStore):
    """Zero-dependency durable plugin store (SQLite by default for local-lab)."""

    def machine_lock(self, uid: str) -> AbstractContextManager:
        return self._lock

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sites (
                name TEXT PRIMARY KEY,
                location TEXT NOT NULL,
                region TEXT NOT NULL,
                description TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS machines (
                external_uid TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                site TEXT NOT NULL,
                owner_project_id INTEGER,
                pool_id INTEGER,
                management_mode TEXT NOT NULL,
                resource_version INTEGER NOT NULL,
                online INTEGER NOT NULL,
                address TEXT,
                gpu_json TEXT NOT NULL,
                cpu_json TEXT,
                ram TEXT NOT NULL,
                labels_json TEXT NOT NULL,
                core_server_id INTEGER,
                last_observed_at TEXT NOT NULL,
                last_synced_at TEXT
            )
            """
        )
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(machines)")}
        if "consumer" not in columns:
            with self._conn:
                self._conn.execute("BEGIN")
                for statement in ALLOCATION_DDL:
                    self._conn.execute(statement)
        for statement in (*CLOUD_DDL, RATE_DDL, VAULT_DDL):
            self._conn.execute(statement)
        self._conn.commit()

    def _execute(self, query: str, params: tuple = ()) -> list[tuple]:
        with self._lock, self._conn:
            return self._conn.execute(query, params).fetchall()
