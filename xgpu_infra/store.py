"""The plugin's own durable inventory store (ADR A05: xgpu-infra owns Sites, Machines and catalogs).

``InventoryStore`` is the port. ``SqlInventoryStore`` holds the parameterized queries both engines
share (identifiers are static; ``?`` placeholders, translated by the PostgreSQL adapter), and every
mutation of a machine is a compare-and-set on ``resource_version`` and ``consumer``.

- ``SqliteInventoryStore``: zero-dependency, local-lab and tests. One lock over the shared connection
  (FastAPI runs sync endpoints in a thread pool), WAL + busy timeout for file databases, schema
  versioned with ``PRAGMA user_version`` (pre-versioning databases adopted, newer ones refused).
- ``xgpu_infra.postgres.PostgresInventoryStore``: production (``XGPU_INFRA_DSN``), also hosting the
  Terraform state and run queue.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from xgpu_infra.domain import (
    AllocationConflict,
    Consumer,
    Machine,
    ManagementMode,
    Site,
)
from xgpu_infra.environments import CLOUD_DDL, RATE_DDL, CatalogStore, SqlCatalogStore
from xgpu_infra.vault import VAULT_DDL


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
    def update_machine(self, machine: Machine) -> Machine: ...
    def delete_machine(self, external_uid: str) -> bool: ...
    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[Machine]: ...


# Allocation columns: shared by PostgreSQL migration 2 and SQLite migration 3.
ALLOCATION_DDL = (
    """ALTER TABLE machines ADD COLUMN consumer TEXT NOT NULL DEFAULT 'unassigned'
       CHECK (consumer IN ('unassigned', 'core', 'harness', 'artex'))""",
    "ALTER TABLE machines ADD COLUMN core_sync_started BOOLEAN NOT NULL DEFAULT FALSE",
    "UPDATE machines SET consumer = 'core', core_sync_started = TRUE WHERE core_server_id IS NOT NULL",
    "CREATE INDEX machines_consumer ON machines(consumer, owner_project_id)",
)

# One column list for every read and write of a machine (the row <-> Machine mapping below).
_MACHINE_COLUMNS = (
    "external_uid",
    "name",
    "site",
    "owner_project_id",
    "pool_id",
    "management_mode",
    "resource_version",
    "online",
    "address",
    "gpu_json",
    "cpu_json",
    "ram",
    "labels_json",
    "core_server_id",
    "last_observed_at",
    "last_synced_at",
    "consumer",
    "core_sync_started",
)
_SELECT_MACHINES = f"SELECT {', '.join(_MACHINE_COLUMNS)} FROM machines"
# Columns an import refreshes; Core publication state and the allocation change only through
# set_consumer / begin_sync / finish_sync / update_machine.
_IMPORTED = ("name", "site", "owner_project_id", "pool_id", "management_mode", "resource_version", "online",
             "address", "gpu_json", "cpu_json", "ram", "labels_json", "last_observed_at")


def _timestamp(value: str | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _machine_to_row(m: Machine) -> tuple[Any, ...]:
    return (
        m.external_uid,
        m.name,
        m.site,
        m.owner_project_id,
        m.pool_id,
        m.management_mode.value,
        m.resource_version,
        m.online,
        m.address,
        json.dumps(list(m.gpu)),
        json.dumps(m.cpu) if m.cpu is not None else None,
        m.ram,
        json.dumps(m.labels),
        m.core_server_id,
        m.last_observed_at.isoformat(),
        m.last_synced_at.isoformat() if m.last_synced_at else None,
        m.consumer.value,
        m.core_sync_started,
    )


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
        last_observed_at=_timestamp(r[14]),
        last_synced_at=_timestamp(r[15]) if r[15] else None,
        consumer=Consumer(r[16]),
        core_sync_started=bool(r[17]),
    )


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
        rows = self._execute("SELECT name, location, region, description, created_at FROM sites ORDER BY name")
        return [
            Site(name=r[0], location=r[1], region=r[2], description=r[3], created_at=_timestamp(r[4]))
            for r in rows
        ]

    def get_machine(self, external_uid: str) -> Machine | None:
        rows = self._execute(f"{_SELECT_MACHINES} WHERE external_uid = ?", (external_uid,))
        return _row_to_machine(rows[0]) if rows else None

    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[Machine]:
        clauses: list[str] = []
        params: list[Any] = []
        if site is not None:
            clauses.append("site = ?")
            params.append(site)
        if project_id is not None:
            clauses.append("owner_project_id = ?")
            params.append(project_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._execute(f"{_SELECT_MACHINES}{where} ORDER BY external_uid", tuple(params))
        return [_row_to_machine(r) for r in rows]

    def save_machine(self, machine: Machine) -> Machine:
        """Insert, or refresh an imported machine whose stored version is exactly one behind."""
        rows = self._execute(
            f"INSERT INTO machines ({', '.join(_MACHINE_COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(_MACHINE_COLUMNS))}) "
            "ON CONFLICT(external_uid) DO UPDATE SET "
            + ", ".join(f"{col} = excluded.{col}" for col in _IMPORTED)
            + " WHERE machines.resource_version = excluded.resource_version - 1 AND machines.consumer = ?"
            " RETURNING external_uid",
            (*_machine_to_row(machine), machine.consumer.value),
        )
        if not rows:
            raise AllocationConflict("Machine changed during import")
        return replace(machine)

    def _checked_update(self, assignments: str, machine: Machine, *values: Any) -> None:
        rows = self._execute(
            f"UPDATE machines SET {assignments} WHERE external_uid = ? AND resource_version = ? AND consumer = ?"
            " RETURNING external_uid",
            (*values, machine.external_uid, machine.resource_version, machine.consumer.value),
        )
        if not rows:
            raise AllocationConflict("Inventory changed. Refresh the machine before retrying.")

    def update_machine(self, machine: Machine) -> Machine:
        """Persist a local change (management mode, Core link) of an unchanged machine; bumps the version."""
        self._checked_update(
            "management_mode = ?, core_server_id = ?, last_synced_at = ?, resource_version = resource_version + 1",
            machine,
            machine.management_mode.value,
            machine.core_server_id,
            machine.last_synced_at.isoformat() if machine.last_synced_at else None,
        )
        return replace(machine, resource_version=machine.resource_version + 1)

    def set_consumer(self, machine: Machine, target: Consumer) -> None:
        self._checked_update(
            "consumer = ?, core_sync_started = FALSE, resource_version = resource_version + 1", machine, target.value
        )

    def begin_sync(self, machine: Machine) -> None:
        self._checked_update("core_sync_started = TRUE, resource_version = resource_version + 1", machine)

    def finish_sync(self, machine: Machine, server_id: int, now: datetime) -> None:
        self._checked_update(
            "core_server_id = ?, last_synced_at = ?",
            replace(machine, resource_version=machine.resource_version + 1),
            server_id,
            now.isoformat(),
        )

    def delete_machine(self, external_uid: str) -> bool:
        """Delete an unassigned machine; False when it is missing or still allocated."""
        return bool(
            self._execute(
                "DELETE FROM machines WHERE external_uid = ? AND consumer = 'unassigned' RETURNING external_uid",
                (external_uid,),
            )
        )


# SQLite schema, applied in order; index i brings the schema to version i + 1. Never edit a
# released migration: append a new one.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        # 1: the initial schema (IF NOT EXISTS: databases created before versioning adopt it as is)
        """
        CREATE TABLE IF NOT EXISTS sites (
            name TEXT PRIMARY KEY,
            location TEXT NOT NULL,
            region TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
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
        """,
    ),
    (
        # 2: every list is filtered by site and/or the caller's project
        "CREATE INDEX IF NOT EXISTS ix_machines_site ON machines (site)",
        "CREATE INDEX IF NOT EXISTS ix_machines_owner_project ON machines (owner_project_id)",
    ),
    # 3: allocation of each machine to one consumer (Core, harness, artex)
    ALLOCATION_DDL,
    # 4: cloud catalogs, environments, public rates and the credential vault
    (*CLOUD_DDL, RATE_DDL, VAULT_DDL),
)
SCHEMA_VERSION = len(MIGRATIONS)


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer plugin version than this one."""


class SqliteInventoryStore(SqlInventoryStore):
    """Zero-dependency durable plugin store (SQLite by default for local-lab)."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        # isolation_level=None: transactions are explicit (BEGIN IMMEDIATE in _transaction)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        if str(db_path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._migrate()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _execute(self, query: str, params: tuple = ()) -> list[tuple]:
        with self._transaction() as conn:
            return conn.execute(query, params).fetchall()

    def machine_lock(self, uid: str) -> AbstractContextManager:
        # one process, one connection: the store lock serializes publication and withdrawal
        return self._lock

    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise SchemaTooNewError(
                f"inventory database schema v{current} is newer than this plugin's v{SCHEMA_VERSION}"
            )
        for version in range(current, SCHEMA_VERSION):
            with self._transaction() as conn:
                for statement in MIGRATIONS[version]:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version + 1}")
