"""Infra owns its schema. Provision the role/schema separately from runtime migrations."""
from contextlib import contextmanager

import psycopg

from xgpu_infra import group_profiles, repository_map, snapshots
from xgpu_infra.domain import AllocationConflict
from xgpu_infra.enrollment import DDL as ENROLLMENT_DDL
from xgpu_infra.environments import CLOUD_DDL, RATE_DDL
from xgpu_infra.gitops import DDL as GITOPS_DDL
from xgpu_infra.pipeline_registry import DDL as PIPELINE_DDL
from xgpu_infra.runner_settings import DDL as SETTINGS_DDL
from xgpu_infra.runs import DDL as RUN_DDL
from xgpu_infra.runs import TEMPLATE_DDL
from xgpu_infra.store import ALLOCATION_DDL, SqlInventoryStore
from xgpu_infra.tfstate import DDL as STATE_DDL
from xgpu_infra.vault import VAULT_DDL
from xgpu_infra.workloads import DDL as WORKLOAD_DDL
from xgpu_infra.workspace import DDL as WORKSPACE_DDL

_MIGRATIONS = (
    """
    CREATE TABLE sites (
        name text PRIMARY KEY CHECK (length(trim(name)) BETWEEN 1 AND 128),
        location text NOT NULL,
        region text NOT NULL,
        description text NOT NULL,
        created_at timestamptz NOT NULL
    );
    CREATE TABLE machines (
        external_uid text PRIMARY KEY CHECK (length(trim(external_uid)) BETWEEN 1 AND 128),
        name text NOT NULL,
        site text NOT NULL REFERENCES sites(name),
        owner_project_id integer,
        pool_id integer,
        management_mode text NOT NULL CHECK (management_mode IN ('observe-only','execution','managed')),
        resource_version integer NOT NULL CHECK (resource_version > 0),
        online boolean NOT NULL,
        address text,
        gpu_json jsonb NOT NULL,
        cpu_json jsonb,
        ram text NOT NULL,
        labels_json jsonb NOT NULL,
        core_server_id integer,
        last_observed_at timestamptz NOT NULL,
        last_synced_at timestamptz
    );
    CREATE INDEX machines_site ON machines(site);
    CREATE INDEX machines_project ON machines(owner_project_id);
    """,
    ";\n".join(ALLOCATION_DDL),
    ";\n".join(CLOUD_DDL),
    RATE_DDL,
    VAULT_DDL,
    STATE_DDL,
    RUN_DDL,
    TEMPLATE_DDL,
    SETTINGS_DDL,
    WORKSPACE_DDL,
    ENROLLMENT_DDL,
    WORKLOAD_DDL,
    GITOPS_DDL,
    PIPELINE_DDL,
    group_profiles.DDL,
    repository_map.DDL,
    snapshots.DDL,
)


class PostgresInventoryStore(SqlInventoryStore):
    def __init__(self, dsn: str):
        self._dsn = dsn
        with self._connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('xgpu_infra.migrations'))")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_versions (version integer PRIMARY KEY)")
            version = conn.execute("SELECT coalesce(max(version),0) FROM schema_versions").fetchone()[0]
            if version > len(_MIGRATIONS):
                raise RuntimeError("Infra database is newer than this plugin")
            for i, migration in enumerate(_MIGRATIONS[version:], start=version + 1):
                conn.execute(migration)
                conn.execute("INSERT INTO schema_versions VALUES (%s)", (i,))

    @contextmanager
    def machine_lock(self, uid: str):
        # Serialize HTTP publication and withdrawal across all plugin replicas.
        with self._connect() as conn:
            locked = conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 1))", (uid,)
            ).fetchone()[0]
            if not locked:
                raise AllocationConflict("A machine operation is already in progress")
            yield

    def group_scope(self,pid):
        with self._connect() as db:
            return group_profiles.resolve(db,pid)

    def group_records(self,pid,scope):
        with self._connect() as db:
            current=group_profiles.resolve(db,pid)
            if not current or current.key!=scope.key:
                raise AllocationConflict("Group changed")
            return group_profiles.records(db,scope)

    def state_connection(self):
        return self._connect()

    def _connect(self):
        return psycopg.connect(self._dsn, options="-c search_path=xgpu_infra", connect_timeout=5)

    def _execute(self, query: str, params: tuple = ()) -> list[tuple]:
        with self._connect() as conn:
            cursor = conn.execute(query.replace("?", "%s"), params)
            return cursor.fetchall() if cursor.description else []
