"""Group membership is resolved on each access, never supplied by a plugin frame."""

import hashlib
from dataclasses import dataclass

from fastapi import HTTPException

DDL = """
CREATE TABLE group_credentials (
 organization_id integer NOT NULL, group_id integer NOT NULL, name text NOT NULL,
 revision integer NOT NULL, encrypted text NOT NULL,
 PRIMARY KEY (organization_id,group_id,name)
);
"""
GROUP_BASE = 1 << 48


@dataclass(frozen=True)
class Scope:
    org: int
    group: int
    name: str
    manage: bool

    @property
    def key(self):
        return f"group:{self.org}:{self.group}"

    def revision(self, revision):
        digest = hashlib.sha256(f"{self.key}:{revision}".encode()).digest()
        return GROUP_BASE + int.from_bytes(digest[:6], "big")


def resolve(db, pid, actor=None):
    if not db.execute("SELECT to_regnamespace('xgpu_infra_access')").fetchone()[0]:
        return None
    row = db.execute(
        """SELECT organization_id,group_id,name,
        (admin_id=%s OR EXISTS(SELECT 1 FROM xgpu_infra_access.admins WHERE id=%s))
        FROM xgpu_infra_access.project_groups WHERE project_id=%s""",
        (actor, actor, pid),
    ).fetchone()
    return Scope(*row) if row else None


def records(db, scope):
    return db.execute(
        """SELECT name,revision,encrypted FROM group_credentials
        WHERE organization_id=%s AND group_id=%s""",
        (scope.org, scope.group),
    ).fetchall()


def group(ctx):
    with ctx.svc.store.state_connection() as db:
        return resolve(db, ctx.project_id, ctx.user_id)


def lookup(ctx, _):
    scope = group(ctx)
    allowed = bool(scope and scope.manage)
    return {
        "scope_id": scope.key if scope else None,
        "can_manage": allowed,
        "scope_label": f"Group · {scope.name}" if scope else "No group assigned",
        "reason": "Only group and platform administrators may change shared credentials."
        if scope
        else "Select a grouped project with a configured hierarchy adapter.",
        "items": ctx.cloud.vault.metadata(ctx.project_id, scope) if allowed else [],
    }


def challenge(ctx, _):
    scope = group(ctx)
    if not scope or not scope.manage:
        raise HTTPException(403, "Group administrator required")
    return ctx.cloud.vault.envelope.challenge((ctx.project_id, scope.key, ctx.user_id))


def save(ctx, inp):
    scope = group(ctx)
    if not scope or not scope.manage:
        raise HTTPException(403, "Group administrator required")
    return ctx.cloud.vault.save(ctx.project_id, inp.data(), scope, ctx.user_id)


def write(store, pid, actor, scope, name, revision, encrypted):
    with store.state_connection() as db:
        if resolve(db, pid, actor) != scope or not scope.manage:
            raise HTTPException(403, "Group membership changed")
        if revision:
            row = db.execute(
                """UPDATE group_credentials SET revision=revision+1,encrypted=%s
                WHERE organization_id=%s AND group_id=%s AND name=%s AND revision=%s RETURNING revision""",
                (encrypted, scope.org, scope.group, name, revision),
            ).fetchone()
        else:
            row = db.execute(
                """INSERT INTO group_credentials VALUES(%s,%s,%s,1,%s)
                ON CONFLICT DO NOTHING RETURNING revision""",
                (scope.org, scope.group, name, encrypted),
            ).fetchone()
        return bool(row)
