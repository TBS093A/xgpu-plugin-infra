"""Application service for xgpu-infra: Site/Machine import, idempotent Core sync, and observe-only protection (INF01)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from xgpu_infra.domain import Machine, ManagementMode, Site
from xgpu_infra.ports import CoreInventoryPort
from xgpu_infra.store import InventoryStore


class ObserveOnlyProtectionError(RuntimeError):
    """Raised when a destructive action is attempted on an observe-only machine (ADR A07)."""


class MachineOwnershipError(PermissionError):
    """Raised when a caller scoped to one project touches a machine owned by another project."""


class MachineDrainingError(RuntimeError):
    """Raised when Core is still draining a machine's work, so it cannot be retired yet."""


class InfraInventoryService:
    """Owns Site/Machine definitions and syncs inventory into XGPU Core via CoreInventoryPort."""

    def __init__(self, store: InventoryStore, core: CoreInventoryPort) -> None:
        self.store = store
        self.core = core

    def register_site(self, name: str, *, location: str = "local-lab", region: str = "local", description: str = "") -> Site:
        return self.store.upsert_site(Site(name=name, location=location, region=region, description=description))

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
        """Idempotently import or refresh a local VM / bare-metal host and sync it to XGPU Core.

        - Observe-only never installs an agent and never takes resources into Terraform.
        - Offline updates ``online=False`` without destroying the machine record.
        """
        now = now or datetime.now(UTC)
        existing = self.store.get_machine(external_uid)
        if (
            existing is not None
            and owner_project_id is not None
            and existing.owner_project_id is not None
            and existing.owner_project_id != owner_project_id
        ):
            raise MachineOwnershipError(f"Machine {external_uid!r} belongs to another project")
        self.register_site(site)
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
        )
        return self._push_to_core(machine, now)

    def _push_to_core(self, machine: Machine, now: datetime) -> tuple[Machine, bool]:
        """Sync ``machine`` to Core and keep it locally only once Core accepted it."""
        res = self.core.import_host(machine)
        synced = replace(machine, core_server_id=res.server_id, last_synced_at=now)
        self.store.save_machine(synced)
        return synced, res.created

    def _get_scoped(self, external_uid: str, project_id: int | None) -> Machine:
        """The machine, if the caller's project may see it (another project's is "not found")."""
        machine = self.store.get_machine(external_uid)
        if machine is None or (project_id is not None and machine.owner_project_id != project_id):
            raise KeyError(f"Machine {external_uid!r} not found")
        return machine

    def sync_site(self, site: str, *, project_id: int | None = None, now: datetime | None = None) -> dict[str, Any]:
        """Idempotently re-sync every machine of ``site`` (of ``project_id``, when given) into XGPU Core."""
        now = now or datetime.now(UTC)
        machines = self.store.list_machines(site=site, project_id=project_id)
        created_count = 0
        updated_count = 0
        for machine in machines:
            _, created = self._push_to_core(machine, now)
            if created:
                created_count += 1
            else:
                updated_count += 1
        return {
            "site": site,
            "total": len(machines),
            "created": created_count,
            "updated": updated_count,
        }

    def list_machines(self, *, site: str | None = None, project_id: int | None = None) -> list[dict[str, Any]]:
        return [m.to_dict() for m in self.store.list_machines(site=site, project_id=project_id)]

    def list_sites(self, *, project_id: int | None = None) -> list[dict[str, Any]]:
        """Sites; scoped to a project, only the sites where that project has machines."""
        sites = self.store.list_sites()
        if project_id is not None:
            names = {m.site for m in self.store.list_machines(project_id=project_id)}
            sites = [s for s in sites if s.name in names]
        return [s.to_dict() for s in sites]

    def destroy_machine(self, external_uid: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Retire a machine from XGPU, then forget it; strictly refuses observe-only machines (ADR A07).

        Core drains the host's work first: while attempts run, the machine is kept and
        ``MachineDrainingError`` says to try again. Once Core parked the host (agent token revoked),
        the record is deleted. The host itself is not torn down: xgpu-infra has no provisioner in
        production, so its lifecycle stays with whoever runs it.
        """
        machine = self._get_scoped(external_uid, project_id)
        if machine.management_mode == ManagementMode.OBSERVE_ONLY:
            raise ObserveOnlyProtectionError(
                f"Machine {external_uid!r} is in observe-only mode and cannot be destroyed by xgpu-infra"
            )
        if machine.core_server_id is not None:
            res = self.core.retire_host(machine)
            if not res.retired:
                raise MachineDrainingError(
                    f"Machine {external_uid!r} still runs {res.remaining_attempts} attempt(s): Core is draining it, "
                    "destroy it again once they finished"
                )
        self.store.delete_machine(external_uid)
        return {"destroyed": True, "retired_in_core": machine.core_server_id is not None, "external_uid": external_uid}

    def change_management_mode(
        self,
        external_uid: str,
        mode: ManagementMode,
        *,
        project_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Promote or demote a machine; Core keeps the agent credential consistent with the mode.

        Promotion out of observe-only leaves the host cordoned in Core until an operator installed the
        agent (its token is issued in Core, never through this plugin). Demotion to observe-only revokes
        the agent token, and Core refuses it while work runs on the host.
        """
        now = now or datetime.now(UTC)
        machine = self._get_scoped(external_uid, project_id)
        previous = machine.management_mode
        if previous == mode:
            return {"changed": False, "machine": machine.to_dict()}
        updated = replace(
            machine, management_mode=mode, resource_version=machine.resource_version + 1, last_observed_at=now
        )
        synced, _ = self._push_to_core(updated, now)
        return {"changed": True, "previous_mode": previous.value, "machine": synced.to_dict()}
