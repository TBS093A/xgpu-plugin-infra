"""Application service for xgpu-infra: hosts, their allocation to one consumer, Core publication (INF01).

A host is first *recorded* (import), then *allocated* to one consumer: Core (scheduled XGPU work),
the harness or artex plugin, or nobody. Only Core-allocated hosts are published to Core (sync);
releasing one retires it in Core first (drain, then park with the agent token revoked).
"""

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
from xgpu_infra.ports import CoreInventoryPort
from xgpu_infra.store import InventoryStore


class ObserveOnlyProtectionError(RuntimeError):
    """Raised when a destructive action is attempted on an observe-only machine (ADR A07)."""


class MachineOwnershipError(PermissionError):
    """Raised when a caller scoped to one project touches a machine owned by another project."""


class MachineDrainingError(AllocationConflict):
    """Raised when Core is still draining a machine's work, so it cannot be released yet."""


class InfraInventoryService:
    """Owns Site/Machine definitions and their allocation; publishes Core's hosts via CoreInventoryPort."""

    def __init__(self, store: InventoryStore, core: CoreInventoryPort) -> None:
        self.store = store
        self.core = core

    # --- sites -----------------------------------------------------------------------------------

    def register_site(self, name: str, *, location: str = "local-lab", region: str = "local", description: str = "") -> Site:
        return self.store.upsert_site(Site(name=name, location=location, region=region, description=description))

    def list_sites(self, project_id: int | None = None, *, consumer: Consumer | None = None) -> list[dict[str, Any]]:
        """Sites with their machine count; scoped (project or consumer), only the sites in use there."""
        counts: dict[str, int] = {}
        for machine in self.store.list_machines(project_id=project_id):
            if consumer is None or machine.consumer == consumer:
                counts[machine.site] = counts.get(machine.site, 0) + 1
        scoped = project_id is not None or consumer is not None
        return [
            {**site.to_dict(), "machine_count": counts.get(site.name, 0)}
            for site in self.store.list_sites()
            if not scoped or site.name in counts
        ]

    # --- machines --------------------------------------------------------------------------------

    def _get_scoped(self, external_uid: str, project_id: int | None) -> Machine:
        """The machine, if the caller's project may see it (another project's is "not found")."""
        machine = self.store.get_machine(external_uid)
        if machine is None or (project_id is not None and machine.owner_project_id != project_id):
            raise KeyError(f"Machine {external_uid!r} not found")
        return machine

    def list_machines(
        self, *, site: str | None = None, project_id: int | None = None, consumer: Consumer | None = None
    ) -> list[dict[str, Any]]:
        return [
            m.to_dict()
            for m in self.store.list_machines(site=site, project_id=project_id)
            if consumer is None or m.consumer == consumer
        ]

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
        """Record or refresh a host, without allocating it or publishing it to Core.

        - Observe-only never installs an agent and never takes resources into Terraform.
        - Offline updates ``online=False`` without destroying the machine record.
        - An allocated host keeps its site, address, pool and mode until it is released.
        """
        now = now or datetime.now(UTC)
        if not site.strip() or not name.strip() or not external_uid.strip():
            raise ValueError("Site, name and external UID are required")
        if len(site) > 128 or len(external_uid) > 128 or len(name) > 200:
            raise ValueError("Site, external UID or host name too long")
        existing = self.store.get_machine(external_uid)
        if (
            existing is not None
            and owner_project_id is not None
            and existing.owner_project_id is not None
            and existing.owner_project_id != owner_project_id
        ):
            raise MachineOwnershipError(f"Machine {external_uid!r} belongs to another project")
        if existing and existing.consumer != Consumer.FREE and (
            existing.site != site
            or (address is not None and address != existing.address)
            or existing.management_mode != management_mode
            or (pool_id is not None and pool_id != existing.pool_id)
        ):
            raise AllocationConflict("Release the machine before changing its site, address, pool or mode.")

        machine = Machine(
            external_uid=external_uid,
            name=name,
            site=site,
            owner_project_id=owner_project_id if owner_project_id is not None else (existing.owner_project_id if existing else None),
            pool_id=pool_id if pool_id is not None else (existing.pool_id if existing else None),
            management_mode=management_mode,
            resource_version=(existing.resource_version + 1) if existing is not None else 1,
            online=online,
            address=address if address is not None else (existing.address if existing else None),
            gpu=tuple(gpu) if gpu is not None else (existing.gpu if existing else ()),
            cpu=cpu if cpu is not None else (existing.cpu if existing else None),
            ram=ram if ram != "0" else (existing.ram if existing else "0"),
            labels=dict(labels) if labels is not None else (dict(existing.labels) if existing else {}),
            core_server_id=existing.core_server_id if existing else None,
            last_observed_at=now,
            last_synced_at=existing.last_synced_at if existing else None,
            consumer=existing.consumer if existing else Consumer.FREE,
            core_sync_started=existing.core_sync_started if existing else False,
        )
        self.store.ensure_site(site)
        return self.store.save_machine(machine), existing is None

    # --- allocation ------------------------------------------------------------------------------

    def allocate(
        self, uid: str, target: Consumer, *, revision: int, project_id: int | None = None, drained: bool = False
    ) -> dict[str, Any]:
        """Assign the machine to ``target`` (``Consumer.FREE`` releases it), at the version the caller saw.

        Releasing a Core host retires it in Core (``MachineDrainingError`` while work still drains);
        releasing a plugin's host needs ``drained``: the operator's confirmation that its work stopped.
        """
        with self.store.machine_lock(uid):
            machine = self._get_scoped(uid, project_id)
            if machine.resource_version != revision:
                raise AllocationConflict("Stale machine version. Refresh inventory.")
            if target == machine.consumer:
                return machine.to_dict()
            if machine.consumer != Consumer.FREE:
                if target != Consumer.FREE:
                    raise AllocationConflict("Release the current allocation before assigning a new consumer.")
                self._withdraw(machine, drained)
            self.store.set_consumer(machine, target)
            return replace(machine, consumer=target, core_sync_started=False, resource_version=revision + 1).to_dict()

    def _withdraw(self, machine: Machine, drained: bool) -> None:
        if machine.consumer != Consumer.CORE:
            if not drained:
                raise AllocationConflict("Confirm that workloads and agents have stopped before release.")
            return
        if machine.core_sync_started and machine.core_server_id is None:
            raise AllocationConflict("Retry Core sync to resolve the pending registration first.")
        if machine.core_server_id is not None:
            res = self.core.retire_host(machine)
            if not res.retired:
                raise MachineDrainingError(
                    f"Machine {machine.external_uid!r} still runs {res.remaining_attempts} attempt(s): "
                    "Core is draining it, release it again once they finished"
                )

    def sync_site(self, site: str, *, project_id: int | None = None, now: datetime | None = None) -> dict[str, Any]:
        """Idempotently publish the Core-allocated machines of ``site`` (of ``project_id``) to XGPU Core."""
        now = now or datetime.now(UTC)
        machines = [
            m for m in self.store.list_machines(site=site, project_id=project_id) if m.consumer == Consumer.CORE
        ]
        created_count = 0
        for machine in machines:
            if self._publish(machine, now):
                created_count += 1
        return {"site": site, "total": len(machines), "created": created_count, "updated": len(machines) - created_count}

    def publish_configured(self, project_id: int, environment: str, hosts: list[dict]) -> int:
        """Publish only compute nodes from this job, never the entire site."""
        published = 0
        for host in hosts:
            machine = self._get_scoped(host["external_uid"], project_id)
            if machine.labels.get("xgpu-environment") != environment:
                raise AllocationConflict("Environment mismatch")
            if machine.consumer == Consumer.CORE and host["role"] != "control_plane":
                self._publish(machine, datetime.now(UTC))
                published += 1
        return published

    def _publish(self, machine: Machine, now: datetime) -> bool:
        # Pin the allocation before HTTP: a timeout may mean Core committed the import.
        with self.store.machine_lock(machine.external_uid):
            self.store.begin_sync(machine)
            res = self.core.import_host(machine)
            self.store.finish_sync(machine, res.server_id, now)
        return res.created

    # --- lifecycle -------------------------------------------------------------------------------

    def destroy_machine(self, external_uid: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Retire a machine from XGPU, then forget it; strictly refuses observe-only machines (ADR A07).

        A Core host is retired in Core first: while attempts run the machine is kept and
        ``MachineDrainingError`` says to try again. A plugin's host must be released by the operator
        first. The host itself is not torn down here: that is a Terraform destroy of its stack.
        """
        machine = self._get_scoped(external_uid, project_id)
        if machine.management_mode == ManagementMode.OBSERVE_ONLY:
            raise ObserveOnlyProtectionError(
                f"Machine {external_uid!r} is in observe-only mode and cannot be destroyed by xgpu-infra"
            )
        retired = machine.consumer == Consumer.CORE and machine.core_server_id is not None
        if machine.consumer != Consumer.FREE:
            self.allocate(external_uid, Consumer.FREE, revision=machine.resource_version, project_id=project_id)
        if not self.store.delete_machine(external_uid):
            raise AllocationConflict("Release the machine first.")
        return {"destroyed": True, "retired_in_core": retired, "external_uid": external_uid}

    def change_management_mode(
        self,
        external_uid: str,
        mode: ManagementMode,
        *,
        project_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Promote or demote a machine; for a published Core host, Core keeps the agent credential consistent.

        Promotion out of observe-only leaves the host cordoned in Core until an operator installed the
        agent (its token is issued in Core, never through this plugin). Demotion to observe-only revokes
        the agent token, and Core refuses it while work runs on the host.
        """
        now = now or datetime.now(UTC)
        machine = self._get_scoped(external_uid, project_id)
        previous = machine.management_mode
        if previous == mode:
            return {"changed": False, "machine": machine.to_dict()}
        changed = replace(machine, management_mode=mode)
        if machine.consumer == Consumer.CORE and machine.core_server_id is not None:
            with self.store.machine_lock(external_uid):
                res = self.core.import_host(changed)  # Core refuses (409) before anything is stored
                changed = replace(changed, core_server_id=res.server_id, last_synced_at=now)
                stored = self.store.update_machine(changed)
        else:
            stored = self.store.update_machine(changed)
        return {"changed": True, "previous_mode": previous.value, "machine": stored.to_dict()}
