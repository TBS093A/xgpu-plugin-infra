"""The plugin's operations and capabilities as one registry of typed handlers (Command pattern).

Each manifest operation / capability maps to a ``Handler``: a Pydantic model for its input and a
use case over ``InfraInventoryService``. The HTTP adapter (``app.py``) only authenticates, resolves
the handler, maps domain errors and wraps the output; it knows no operation by name. ``create_app``
refuses to start when the manifest and this registry disagree, so a declared operation can never
fall through to "unsupported" and an implemented one can never be unreachable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from xgpu_infra.collectors import (
    CollectorProfileRequest,
    TargetKind,
    render_collector_profile,
)
from xgpu_infra.domain import ManagementMode
from xgpu_infra.quarantine import (
    ArtifactKind,
    QuarantineScanRequest,
    resolve_quarantine_dir,
    run_quarantine_scan,
)
from xgpu_infra.service import InfraInventoryService

# --- inputs --------------------------------------------------------------------------------------


class _Input(BaseModel):
    # ``project_id`` is resolved from the delegation token by the adapter, never read from here
    model_config = ConfigDict(extra="ignore", frozen=True)


class SiteFilterInput(_Input):
    site: str | None = None


class SiteInput(_Input):
    site: str = Field(min_length=1, max_length=128)


class MachineRefInput(_Input):
    external_uid: str = Field(min_length=1, max_length=128)


class ModeChangeInput(MachineRefInput):
    management_mode: ManagementMode


class ImportHostInput(MachineRefInput):
    name: str = Field(min_length=1, max_length=200)
    site: str = Field(min_length=1, max_length=128)
    pool_id: int | None = None
    management_mode: ManagementMode = ManagementMode.OBSERVE_ONLY
    online: bool = True
    address: str | None = Field(default=None, max_length=255)
    gpu: list[dict[str, Any]] | None = None
    cpu: dict[str, Any] | None = None
    ram: str = "0"
    labels: dict[str, str] | None = None


class CollectorProfileInput(_Input):
    target_kind: TargetKind
    site: str = Field(min_length=1, max_length=128)
    otlp_gateway_endpoint: str = Field(min_length=1, max_length=512)
    has_nvidia_gpu: bool = False
    scrape_interval_seconds: int = Field(default=15, ge=1, le=3600)
    buffer_max_mb: int = Field(default=256, ge=1, le=65536)


class ScanInput(_Input):
    repo_url: str = Field(min_length=1, max_length=512)
    commit_sha: str
    quarantine_dir: str = Field(min_length=1, max_length=512)
    artifact_kind: ArtifactKind = ArtifactKind.REPO
    adapter_version: str = "1.0.0"
    runtime_profile: str = "untrusted_workload"


# --- use cases -----------------------------------------------------------------------------------


def _machines(svc: InfraInventoryService, inp: SiteFilterInput, pid: int | None) -> dict[str, Any]:
    items = svc.list_machines(site=inp.site, project_id=pid)
    # the counts feed the dashboard section's stat cards (manifest ui)
    return {
        "items": items,
        "site_count": len({m.get("site") for m in items}),
        "online_count": sum(1 for m in items if m.get("online")),
    }


def _inventory(svc: InfraInventoryService, inp: SiteFilterInput, pid: int | None) -> dict[str, Any]:
    return {"sites": svc.list_sites(project_id=pid), "machines": svc.list_machines(site=inp.site, project_id=pid)}


def _import_host(svc: InfraInventoryService, inp: ImportHostInput, pid: int | None) -> dict[str, Any]:
    machine, created = svc.import_host(
        external_uid=inp.external_uid,
        name=inp.name,
        site=inp.site,
        owner_project_id=pid,
        pool_id=inp.pool_id,
        management_mode=inp.management_mode,
        online=inp.online,
        address=inp.address,
        gpu=inp.gpu,
        cpu=inp.cpu,
        ram=inp.ram,
        labels=inp.labels,
    )
    return {"created": created, "machine": machine.to_dict()}


def _sync_site(svc: InfraInventoryService, inp: SiteInput, pid: int | None) -> dict[str, Any]:
    return svc.sync_site(inp.site, project_id=pid)


def _destroy(svc: InfraInventoryService, inp: MachineRefInput, pid: int | None) -> dict[str, Any]:
    return svc.destroy_machine(inp.external_uid, project_id=pid)


def _change_mode(svc: InfraInventoryService, inp: ModeChangeInput, pid: int | None) -> dict[str, Any]:
    return svc.change_management_mode(inp.external_uid, inp.management_mode, project_id=pid)


def _collector_profile(_svc: InfraInventoryService, inp: CollectorProfileInput, pid: int | None) -> dict[str, Any]:
    return render_collector_profile(
        CollectorProfileRequest(
            target_kind=inp.target_kind,
            site=inp.site,
            otlp_gateway_endpoint=inp.otlp_gateway_endpoint,
            project_id=pid,
            has_nvidia_gpu=inp.has_nvidia_gpu,
            scrape_interval_seconds=inp.scrape_interval_seconds,
            buffer_max_mb=inp.buffer_max_mb,
        )
    )


def _scan(_svc: InfraInventoryService, inp: ScanInput, _pid: int | None) -> dict[str, Any]:
    report = run_quarantine_scan(
        QuarantineScanRequest(
            repo_url=inp.repo_url,
            commit_sha=inp.commit_sha,
            quarantine_dir=str(resolve_quarantine_dir(inp.quarantine_dir)),
            artifact_kind=inp.artifact_kind,
            adapter_version=inp.adapter_version,
            runtime_profile=inp.runtime_profile,
        )
    )
    return report.to_dict()


# --- registry ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handler:
    input_model: type[_Input]
    run: Callable[[InfraInventoryService, Any, int | None], Any]
    steps: tuple[str, ...]

    def __call__(self, svc: InfraInventoryService, raw_input: Mapping[str, Any], project_id: int | None) -> Any:
        """Validate the input (a ``ValidationError`` is a ``ValueError``: 422) and run the use case."""
        return self.run(svc, self.input_model.model_validate(dict(raw_input)), project_id)


OPERATIONS: dict[str, Handler] = {
    "infra.list_machines": Handler(SiteFilterInput, _machines, ("list_machines",)),
    "infra.import_host": Handler(ImportHostInput, _import_host, ("record_machine", "sync_core_api")),
    "infra.sync_inventory": Handler(SiteInput, _sync_site, ("sync_site",)),
    "infra.destroy_machine": Handler(MachineRefInput, _destroy, ("retire_in_core", "forget_machine")),
    "infra.change_management_mode": Handler(ModeChangeInput, _change_mode, ("change_management_mode", "sync_core_api")),
    "infra.render_collector_profile": Handler(CollectorProfileInput, _collector_profile, ("render_collector_profile",)),
    "infra.scan_source": Handler(ScanInput, _scan, ("quarantine_scan",)),
}

CAPABILITIES: dict[str, Handler] = {
    "infra.inventory.read": Handler(SiteFilterInput, _inventory, ()),
    "infra.host.import": Handler(ImportHostInput, _import_host, ()),
    "infra.machine.destroy": Handler(MachineRefInput, _destroy, ()),
    "infra.collector.profile": Handler(CollectorProfileInput, _collector_profile, ()),
    "infra.artifact.scan": Handler(ScanInput, _scan, ()),
}


def registry_mismatches(manifest: Mapping[str, Any]) -> list[str]:
    """Where the manifest and the registry disagree (empty: every declaration has exactly one handler)."""
    problems: list[str] = []
    for kind, key, registry in (("operation", "operations", OPERATIONS), ("capability", "capabilities", CAPABILITIES)):
        declared = {entry["name"] for entry in manifest.get(key, [])}
        problems += [f"{kind} {name!r} is declared but has no handler" for name in sorted(declared - set(registry))]
        problems += [f"{kind} {name!r} has a handler but is not declared" for name in sorted(set(registry) - declared)]
    return problems
