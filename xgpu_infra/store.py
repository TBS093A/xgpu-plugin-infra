"""The plugin's own durable inventory store (ADR A05: xgpu-infra owns Sites and Machines).

``InventoryStore`` is the port; ``SqliteInventoryStore`` the zero-dependency adapter used for
local-lab and the container (``XGPU_INFRA_DB`` on the ``/data`` volume).

- Thread-safe: FastAPI runs sync endpoints in a thread pool and they share one connection, so every
  statement runs under one lock (SQLite serialises writers anyway).
- File databases use WAL and a busy timeout, so a reader never blocks behind a writer.
- The schema is versioned with ``PRAGMA user_version``: each migration runs once, in order, in a
  transaction; a database newer than this code is refused instead of being written to.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TypeVar

from xgpu_infra.domain import Machine, ManagementMode, Site

T = TypeVar("T")


class InventoryStore(Protocol):
    def upsert_site(self, site: Site) -> Site: ...
    def list_sites(self) -> list[Site]: ...
    def get_machine(self, external_uid: str) -> Machine | None: ...
    def save_machine(self, machine: Machine) -> Machine: ...
    def delete_machine(self, external_uid: str) -> bool: ...
    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[Machine]: ...


# Applied in order; index i brings the schema to version i + 1. Never edit a released migration:
# append a new one.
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
)
SCHEMA_VERSION = len(MIGRATIONS)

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
)
_SELECT_MACHINES = f"SELECT {', '.join(_MACHINE_COLUMNS)} FROM machines"
_UPSERT_MACHINE = (
    f"INSERT INTO machines ({', '.join(_MACHINE_COLUMNS)}) VALUES ({', '.join('?' * len(_MACHINE_COLUMNS))}) "
    "ON CONFLICT(external_uid) DO UPDATE SET "
    + ", ".join(f"{col} = excluded.{col}" for col in _MACHINE_COLUMNS[1:])
)


def _machine_to_row(machine: Machine) -> tuple[Any, ...]:
    return (
        machine.external_uid,
        machine.name,
        machine.site,
        machine.owner_project_id,
        machine.pool_id,
        machine.management_mode.value,
        machine.resource_version,
        1 if machine.online else 0,
        machine.address,
        json.dumps(list(machine.gpu)),
        json.dumps(machine.cpu) if machine.cpu is not None else None,
        machine.ram,
        json.dumps(machine.labels),
        machine.core_server_id,
        machine.last_observed_at.isoformat(),
        machine.last_synced_at.isoformat() if machine.last_synced_at else None,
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
        gpu=tuple(json.loads(r[9])),
        cpu=json.loads(r[10]) if r[10] else None,
        ram=r[11],
        labels=json.loads(r[12]),
        core_server_id=r[13],
        last_observed_at=datetime.fromisoformat(r[14]),
        last_synced_at=datetime.fromisoformat(r[15]) if r[15] else None,
    )


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer plugin version than this one."""


class SqliteInventoryStore:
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

    def _read(self, query: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            return query(self._conn)

    def schema_version(self) -> int:
        return int(self._read(lambda c: c.execute("PRAGMA user_version").fetchone()[0]))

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

    def upsert_site(self, site: Site) -> Site:
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO sites (name, location, region, description, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    location = excluded.location,
                    region = excluded.region,
                    description = excluded.description
                """,
                (site.name, site.location, site.region, site.description, site.created_at.isoformat()),
            )
        return site

    def list_sites(self) -> list[Site]:
        rows = self._read(
            lambda c: c.execute(
                "SELECT name, location, region, description, created_at FROM sites ORDER BY name"
            ).fetchall()
        )
        return [
            Site(name=r[0], location=r[1], region=r[2], description=r[3], created_at=datetime.fromisoformat(r[4]))
            for r in rows
        ]

    def get_machine(self, external_uid: str) -> Machine | None:
        row = self._read(
            lambda c: c.execute(f"{_SELECT_MACHINES} WHERE external_uid = ?", (external_uid,)).fetchone()
        )
        return _row_to_machine(row) if row else None

    def save_machine(self, machine: Machine) -> Machine:
        with self._transaction() as conn:
            conn.execute(_UPSERT_MACHINE, _machine_to_row(machine))
        return machine

    def delete_machine(self, external_uid: str) -> bool:
        with self._transaction() as conn:
            return conn.execute("DELETE FROM machines WHERE external_uid = ?", (external_uid,)).rowcount > 0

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
        rows = self._read(
            lambda c: c.execute(f"{_SELECT_MACHINES}{where} ORDER BY external_uid", tuple(params)).fetchall()
        )
        return [_row_to_machine(r) for r in rows]
