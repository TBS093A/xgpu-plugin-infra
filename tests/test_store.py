"""SqliteInventoryStore: versioned migrations, adoption of pre-versioning databases, thread safety."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from xgpu_infra.domain import Machine, ManagementMode
from xgpu_infra.store import (
    MIGRATIONS,
    SCHEMA_VERSION,
    SchemaTooNewError,
    SqliteInventoryStore,
)


def _machine(uid: str, project: int | None = 1, site: str = "lab") -> Machine:
    return Machine(external_uid=uid, name=uid, site=site, owner_project_id=project, management_mode=ManagementMode.MANAGED)


def test_a_new_database_is_migrated_to_the_current_schema_and_reopens_without_changes(tmp_path: Path):
    db = tmp_path / "infra.db"
    store = SqliteInventoryStore(db)
    assert store.schema_version() == SCHEMA_VERSION
    store.save_machine(_machine("vm-1"))

    reopened = SqliteInventoryStore(db)
    assert reopened.schema_version() == SCHEMA_VERSION
    assert reopened.get_machine("vm-1").name == "vm-1"
    indexes = {r[1] for r in sqlite3.connect(db).execute("PRAGMA index_list(machines)")}
    assert {"ix_machines_site", "ix_machines_owner_project"} <= indexes
    assert sqlite3.connect(db).execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_a_database_from_before_versioning_is_adopted_with_its_data(tmp_path: Path):
    db = tmp_path / "legacy.db"
    legacy = sqlite3.connect(db)
    for statement in MIGRATIONS[0]:  # the unversioned schema plugin <= 1.2 created
        legacy.execute(statement)
    legacy.execute(
        "INSERT INTO machines VALUES ('old-1','old','lab',1,NULL,'managed',3,1,NULL,'[]',NULL,'0','{}',7,"
        "'2026-12-01T00:00:00+00:00',NULL)"
    )
    legacy.commit()
    legacy.close()

    store = SqliteInventoryStore(db)
    assert store.schema_version() == SCHEMA_VERSION
    old = store.get_machine("old-1")
    assert old.resource_version == 3 and old.core_server_id == 7


def test_a_database_newer_than_the_code_is_refused(tmp_path: Path):
    db = tmp_path / "future.db"
    sqlite3.connect(db).execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(SchemaTooNewError):
        SqliteInventoryStore(db)


def test_concurrent_writers_and_readers_share_one_store_safely(tmp_path: Path):
    store = SqliteInventoryStore(tmp_path / "infra.db")

    def work(i: int) -> int:
        store.save_machine(_machine(f"vm-{i}", project=i % 3))
        return len(store.list_machines(project_id=i % 3))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(work, range(200)))
    assert len(store.list_machines()) == 200
    assert len(store.list_machines(project_id=0)) == 67
    assert store.delete_machine("vm-0") is True and store.delete_machine("vm-0") is False


def test_a_failed_write_rolls_back(tmp_path: Path):
    store = SqliteInventoryStore(tmp_path / "infra.db")
    store.save_machine(_machine("vm-1"))
    with pytest.raises(sqlite3.Error), store._transaction() as conn:
        conn.execute("DELETE FROM machines")
        conn.execute("INSERT INTO no_such_table VALUES (1)")
    assert store.get_machine("vm-1") is not None
