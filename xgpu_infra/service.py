"""Application service for xgpu-infra: Site/Machine import, idempotent Core sync, and observe-only protection (INF01)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from xgpu_infra.domain import (
    AllocationConflict,
    Consumer,
    Machine,
    ManagementMode,
    Site,
)
from xgpu_infra.ports import CoreInventoryPort, InventoryStore


class ObserveOnlyProtectionError(RuntimeError):
    """Raised when a destructive action is attempted on an observe-only machine (ADR A07)."""


class InfraInventoryService:
    """Owns Site/Machine definitions and syncs inventory into XGPU Core via CoreInventoryPort."""

    def __init__(self, store: InventoryStore, core: CoreInventoryPort) -> None:
        self.store = store
        self.core = core

    def register_site(self, name: str, *, location: str = "local-lab", region: str = "local", description: str = "") -> Site:
        return self.store.upsert_site(Site(name=name, location=location, region=region, description=description))

    def list_sites(self, project_id: int | None = None, *, consumer: Consumer | None = None) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for machine in self.store.list_machines(project_id=project_id):
            if consumer is not None and machine.consumer != consumer:
                continue
            counts[machine.site] = counts.get(machine.site, 0) + 1
        return [
            {**site.to_dict(), "machine_count": counts.get(site.name, 0)}
            for site in self.store.list_sites()
            if (project_id is None and consumer is None) or site.name in counts
        ]

    def _machine(self, uid: str, project_id: int | None) -> Machine:
        machine = self.store.get_machine(uid)
        if machine is None or (project_id is not None and machine.owner_project_id != project_id):
            raise KeyError(f"Machine {uid!r} not found")
        return machine

    def allocate(self, uid: str, target: Consumer, *, revision: int,
                 project_id: int | None = None, drained: bool = False) -> dict[str, Any]:
        with self.store.machine_lock(uid):
            machine = self._machine(uid, project_id)
            return self._allocate(machine, target, revision, drained)

    def _allocate(self, machine: Machine, target: Consumer, revision: int, drained: bool) -> dict[str, Any]:
        if machine.resource_version != revision:
            raise AllocationConflict("Stale machine version. Refresh inventory.")
        if target == machine.consumer:
            return machine.to_dict()
        if machine.consumer != Consumer.FREE:
            if target != Consumer.FREE:
                raise AllocationConflict("Release the current allocation before assigning a new consumer.")
            if not drained:
                raise AllocationConflict("Confirm that workloads and agents have stopped before release.")
            if machine.core_sync_started:
                if machine.core_server_id is None:
                    raise AllocationConflict("Retry Core sync to resolve the pending registration first.")
                parked = replace(machine, management_mode=ManagementMode.OBSERVE_ONLY, online=False)
                result = self.core.import_host(parked)
                if (result.server_id != machine.core_server_id or result.created
                        or result.lifecycle not in {"CORDONED", "MAINTENANCE", "QUARANTINED"}):
                    raise AllocationConflict("Core did not confirm the original server is blocked for scheduling.")
        self.store.set_consumer(machine, target)
        return replace(machine, consumer=target, core_sync_started=False, resource_version=revision + 1).to_dict()

    def import_host(
        self,
        *,
        external_uid: str,
        name: str,
        site: str,
        owner_project_id: int | None = None,
        pool_id: int | None = None,
        management_mode: ManagementMode = ManagementMode.OBSERVE_ONLY,
        online: bool = True,
        address: str | None = None,
        gpu: list[dict[str, Any]] | None = None,
        cpu: dict[str, Any] | None = None,
        ram: str = "0",
        labels: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> tuple[Machine, bool]:
        """Record a host without implicitly allocating it or publishing it to Core.

        - Observe-only never installs an agent and never takes resources into Terraform.
        - Offline updates ``online=False`` without destroying the machine record.
        """
        now = now or datetime.now(UTC)
        if not site.strip() or not name.strip() or not external_uid.strip():
            raise ValueError("Site, name and external UID are required")
        existing = self.store.get_machine(external_uid)
        if existing and existing.owner_project_id != owner_project_id and owner_project_id is not None:
            raise ValueError("Host belongs to another project")
        if len(site) > 128 or len(external_uid) > 128 or len(name) > 200:
            raise ValueError("Site, external UID or host name too long")
        if existing and existing.consumer != Consumer.FREE and (
            existing.site != site or (address is not None and address != existing.address)
            or existing.management_mode != management_mode
            or (pool_id is not None and pool_id != existing.pool_id)
        ):
            raise AllocationConflict("Release the machine before changing its site, address, pool or mode.")
        next_rev = (existing.resource_version + 1) if existing is not None else 1

        machine = Machine(
            external_uid=external_uid,
            name=name,
            site=site,
            owner_project_id=owner_project_id if owner_project_id is not None else (existing.owner_project_id if existing else None),
            pool_id=pool_id if pool_id is not None else (existing.pool_id if existing else None),
            management_mode=management_mode,
            resource_version=next_rev,
            online=online,
            address=address if address is not None else (existing.address if existing else None),
            gpu=tuple(gpu) if gpu is not None else (existing.gpu if existing else ()),
            cpu=cpu if cpu is not None else (existing.cpu if existing else None),
            ram=ram if ram != "0" else (existing.ram if existing else "0"),
            labels=dict(labels) if labels is not None else (dict(existing.labels) if existing else {}),
            core_server_id=existing.core_server_id if existing else None,
            last_observed_at=now,
            consumer=existing.consumer if existing else Consumer.FREE,
            core_sync_started=existing.core_sync_started if existing else False,
            last_synced_at=existing.last_synced_at if existing else None,
        )
        self.store.ensure_site(site)
        return self.store.save_machine(machine), existing is None

    def sync_site(self, site: str, *, project_id: int | None = None, now: datetime | None = None) -> dict[str, Any]:
        """Idempotently re-sync Core-assigned machines of ``site`` into XGPU Core."""
        now = now or datetime.now(UTC)
        machines = [m for m in self.store.list_machines(site=site, project_id=project_id)
                    if m.consumer == Consumer.CORE]
        created_count = 0
        updated_count = 0
        for machine in machines:
            # Pin the allocation before HTTP. A timeout may mean Core committed the import.
            with self.store.machine_lock(machine.external_uid):
                self.store.begin_sync(machine)
                res = self.core.import_host(machine)
                self.store.finish_sync(machine, res.server_id, now)
            if res.created:
                created_count += 1
            else:
                updated_count += 1
        return {
            "site": site,
            "total": len(machines),
            "created": created_count,
            "updated": updated_count,
        }

    def list_machines(self, *, site: str | None = None, project_id: int | None = None,
                      consumer: Consumer | None = None) -> list[dict[str, Any]]:
        return [m.to_dict() for m in self.store.list_machines(site=site, project_id=project_id)
                if consumer is None or m.consumer == consumer]

    def destroy_machine(self, external_uid: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Destroy a managed machine; strictly refuses observe-only machines (ADR A07)."""
        machine = self._machine(external_uid, project_id)
        if machine.management_mode == ManagementMode.OBSERVE_ONLY:
            raise ObserveOnlyProtectionError(
                f"Machine {external_uid!r} is in observe-only mode and cannot be destroyed by xgpu-infra"
            )
        if not self.store.delete_machine(external_uid):
            raise AllocationConflict("Release the machine first.")
        return {"destroyed": True, "external_uid": external_uid}
