"""Per-project settings of the provisioning runner, kept beside the project's cloud credentials.

Today: the Kubespray release clusters are installed and upgraded with. A run pins the version it was
queued with (it is part of the run's policy fingerprint), so changing it never alters a reviewed plan.
"""

from __future__ import annotations

import re
from typing import Any

from psycopg.rows import tuple_row

from xgpu_infra import templates

DDL = """
CREATE TABLE runner_settings (
 project_id integer PRIMARY KEY, kubespray_version text NOT NULL,
 updated timestamptz NOT NULL DEFAULT now()
);
"""
_VERSION = re.compile(r"^v2\.\d{1,3}\.\d{1,3}$")


def kubespray_version(db, pid: int) -> str:
    cursor = db.cursor(row_factory=tuple_row)  # callers may use dict rows on the connection
    row = cursor.execute("SELECT kubespray_version FROM runner_settings WHERE project_id=%s", (pid,)).fetchone()
    return row[0] if row else templates.kubespray_versions()["default"]


def describe(db, pid: int) -> dict[str, Any]:
    known = templates.kubespray_versions()
    version = kubespray_version(db, pid)
    return {
        "kubespray_version": version,
        "kubespray_default": known["default"],
        "kubespray_tested": known["tested"],
        "kubespray_repository": known["repository"],
        "kubespray_tested_version": version in known["tested"],
    }


def save(db, pid: int, data: dict[str, Any]) -> dict[str, Any]:
    version = str(data.get("kubespray_version", "")).strip()
    if not _VERSION.fullmatch(version):
        raise ValueError("Kubespray version is a release tag such as v2.27.0")
    db.execute(
        """INSERT INTO runner_settings(project_id,kubespray_version) VALUES (%s,%s)
        ON CONFLICT(project_id) DO UPDATE SET kubespray_version=excluded.kubespray_version, updated=now()""",
        (pid, version),
    )
    return describe(db, pid)
