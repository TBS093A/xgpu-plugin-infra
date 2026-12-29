"""The plugin's operations and capabilities as one registry of typed handlers (Command pattern).

Each manifest operation / capability maps to a ``Handler``: a Pydantic model for its input, a use
case run with the caller's ``CallContext`` and an access ``Policy``. The HTTP adapter (``app.py``)
only authenticates, resolves the handler, maps domain errors and wraps the output; it knows no
operation by name. ``create_app`` refuses to start when the manifest and this registry disagree, so
a declared operation can never fall through to "unsupported" and an implemented one can never be
unreachable.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from xgpu_infra import (
    charges,
    connection_pool,
    enrollment,
    finops,
    gitops,
    group_profiles,
    pipeline_registry,
    resource_graph,
    runner_settings,
    runs,
    snapshots,
    templates,
    tfstate,
    workloads,
    workspace,
)
from xgpu_infra.collectors import (
    CollectorProfileRequest,
    TargetKind,
    render_collector_profile,
)
from xgpu_infra.domain import Consumer, ManagementMode
from xgpu_infra.environments import Environment, ProjectCloud
from xgpu_infra.quarantine import (
    ArtifactKind,
    QuarantineScanRequest,
    resolve_quarantine_dir,
    run_quarantine_scan,
)
from xgpu_infra.service import InfraInventoryService

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


class AccessDenied(PermissionError):
    """The call is authenticated but not allowed for this operation (HTTP 403)."""


class ServiceDisabled(RuntimeError):
    """The operation's backing service is not configured in this deployment (HTTP 503)."""


@dataclass(frozen=True)
class CallContext:
    svc: InfraInventoryService
    cloud: ProjectCloud
    project_id: int | None  # the delegation token's project, else the requested one (dev mode)
    consumer: Consumer | None  # set when a consumer plugin (harness, artex) calls on its own behalf
    signed: bool  # a verified delegation token (never in the insecure dev mode)
    user_id: int | None = None


class Policy(enum.Enum):
    ANY = "any"
    PROJECT = "project"  # a Core project of a person, never a consumer plugin
    SIGNED_PROJECT = "signed_project"  # PROJECT, and through a verified delegation token
    GLOBAL = "global"  # platform-wide state: refused when scoped to a project

    def check(self, ctx: CallContext) -> None:
        if self is Policy.GLOBAL and ctx.project_id is not None:
            raise AccessDenied("Sites are global")
        if self in (Policy.PROJECT, Policy.SIGNED_PROJECT) and (
            ctx.project_id is None or ctx.project_id < 1 or ctx.consumer is not None
        ):
            raise AccessDenied("Choose a Core project")
        if self is Policy.SIGNED_PROJECT and not ctx.signed:
            raise AccessDenied("Signed project delegation required")


# --- inputs --------------------------------------------------------------------------------------


class _Input(BaseModel):
    # ``project_id`` is resolved from the delegation token by the adapter, never read from here
    model_config = ConfigDict(extra="ignore", frozen=True)


class RawInput(BaseModel):
    """Input validated by the use case itself (cloud catalog models); ``project_id`` is dropped."""

    model_config = ConfigDict(extra="allow", frozen=True)

    def data(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if k != "project_id"}


class NoInput(_Input):
    pass


class SiteFilterInput(_Input):
    site: str | None = None


class SiteInput(_Input):
    site: str = Field(min_length=1, max_length=128)


class RegisterSiteInput(_Input):
    name: str = Field(min_length=1, max_length=128)
    location: str = "local-lab"
    region: str = "local"
    description: str = ""


class MachineRefInput(_Input):
    external_uid: str = Field(min_length=1, max_length=128)


class ModeChangeInput(MachineRefInput):
    management_mode: ManagementMode


class ReleaseWorkerInput(MachineRefInput):
    resource_version: int = Field(ge=1)
    drained: bool


def _release_worker(ctx, inp):
    machine = ctx.svc.store.get_machine(inp.external_uid)
    if (not inp.drained or not machine or machine.owner_project_id != ctx.project_id
            or machine.labels.get("xgpu-role") != "worker" or not machine.labels.get("xgpu-environment")):
        raise ValueError("Confirm that the selected project worker is drained")
    if machine.consumer == Consumer.FREE:
        return {"machine": machine.to_dict()}
    return {"machine": ctx.svc.allocate(inp.external_uid, Consumer.FREE, revision=inp.resource_version,
                                        project_id=ctx.project_id, drained=True)}


class AllocateInput(MachineRefInput):
    consumer: Consumer
    resource_version: int = Field(ge=1)
    drained: bool = False


class ImportHostInput(MachineRefInput):
    name: str = Field(min_length=1, max_length=200)
    site: str = Field(min_length=1, max_length=128)
    pool_id: int | None = None
    management_mode: ManagementMode = ManagementMode.OBSERVE_ONLY
    online: bool = False  # an inventory record is no proof of liveness
    address: str | None = Field(default=None, max_length=255)
    gpu: list[dict[str, Any]] | None = None
    cpu: dict[str, Any] | None = None
    ram: str = "0"
    labels: dict[str, str] | None = None


class CollectorProfileInput(_Input):
    target_kind: TargetKind
    site: str = Field(min_length=1, max_length=128)
    otlp_gateway_endpoint: str = Field(min_length=1, max_length=512)
    server_id: int | None = None
    bearer_auth: bool = False
    has_nvidia_gpu: bool = False
    scrape_interval_seconds: int = Field(default=15, ge=1, le=3600)
    buffer_max_mb: int = Field(default=128, ge=1, le=65536)


class ScanInput(_Input):
    repo_url: str = Field(min_length=1, max_length=512)
    commit_sha: str
    quarantine_dir: str = Field(min_length=1, max_length=512)
    artifact_kind: ArtifactKind = ArtifactKind.REPO
    adapter_version: str = "1.0.0"
    runtime_profile: str = "untrusted_workload"


# --- use cases: inventory ------------------------------------------------------------------------


def _machines(ctx: CallContext, inp: SiteFilterInput) -> dict[str, Any]:
    items = ctx.svc.list_machines(site=inp.site, project_id=ctx.project_id, consumer=ctx.consumer)
    # the counts feed the dashboard section's stat cards (manifest ui)
    return {
        "items": items,
        "site_count": len({m.get("site") for m in items}),
        "online_count": sum(1 for m in items if m.get("online")),
    }


def _sites(ctx: CallContext, _inp: NoInput) -> dict[str, Any]:
    return {"items": ctx.svc.list_sites(ctx.project_id, consumer=ctx.consumer)}


def _register_site(ctx: CallContext, inp: RegisterSiteInput) -> dict[str, Any]:
    site = ctx.svc.register_site(inp.name.strip(), location=inp.location, region=inp.region, description=inp.description)
    return {"site": site.to_dict()}


def _inventory(ctx: CallContext, inp: SiteFilterInput) -> dict[str, Any]:
    return {
        "sites": ctx.svc.list_sites(ctx.project_id, consumer=ctx.consumer),
        "machines": ctx.svc.list_machines(site=inp.site, project_id=ctx.project_id, consumer=ctx.consumer),
    }


def _import_host(ctx: CallContext, inp: ImportHostInput) -> dict[str, Any]:
    machine, created = ctx.svc.import_host(
        external_uid=inp.external_uid.strip(),
        name=inp.name.strip(),
        site=inp.site.strip(),
        owner_project_id=ctx.project_id,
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


def _allocate(ctx: CallContext, inp: AllocateInput) -> dict[str, Any]:
    machine = ctx.svc.allocate(
        inp.external_uid, inp.consumer, revision=inp.resource_version, project_id=ctx.project_id, drained=inp.drained
    )
    return {"machine": machine}


def _sync_site(ctx: CallContext, inp: SiteInput) -> dict[str, Any]:
    return ctx.svc.sync_site(inp.site, project_id=ctx.project_id)


def _destroy(ctx: CallContext, inp: MachineRefInput) -> dict[str, Any]:
    return ctx.svc.destroy_machine(inp.external_uid, project_id=ctx.project_id)


def _change_mode(ctx: CallContext, inp: ModeChangeInput) -> dict[str, Any]:
    return ctx.svc.change_management_mode(inp.external_uid, inp.management_mode, project_id=ctx.project_id)


def _collector_profile(ctx: CallContext, inp: CollectorProfileInput) -> dict[str, Any]:
    return render_collector_profile(
        CollectorProfileRequest(
            target_kind=inp.target_kind,
            site=inp.site,
            otlp_gateway_endpoint=inp.otlp_gateway_endpoint,
            project_id=ctx.project_id,
            server_id=inp.server_id,
            bearer_auth=inp.bearer_auth,
            has_nvidia_gpu=inp.has_nvidia_gpu,
            scrape_interval_seconds=inp.scrape_interval_seconds,
            buffer_max_mb=inp.buffer_max_mb,
        )
    )


def _scan(_ctx: CallContext, inp: ScanInput) -> dict[str, Any]:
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


# --- use cases: cloud catalogs, credentials, environments ---------------------------------------


def _cloud(call: Callable[[ProjectCloud, int, dict[str, Any]], Any]) -> Callable[[CallContext, RawInput], Any]:
    def run(ctx: CallContext, inp: RawInput) -> Any:
        return call(ctx.cloud, ctx.project_id, inp.data())

    return run


def _public_offers(ctx: CallContext, inp: RawInput) -> dict[str, Any]:
    return ctx.cloud.offers(**inp.data())


# --- use cases: Terraform state and runs ---------------------------------------------------------


def _states(history: bool) -> Callable[[CallContext, NoInput], Any]:
    def run(ctx: CallContext, _inp: NoInput) -> Any:
        if not os.getenv("XGPU_TF_CONFIG_FILE"):
            raise ServiceDisabled("Terraform storage is disabled")
        return tfstate.metadata(ctx.svc.store.state_connection, ctx.project_id, history)

    return run


def _tf_run(op: str) -> Callable[[CallContext, RawInput], Any]:
    def run(ctx: CallContext, inp: RawInput) -> Any:
        return runs.operation(ctx.svc.store, op, ctx.project_id, inp.data())

    return run


class SnapshotInput(_Input):
    environment: str


class TemplatesInput(_Input):
    template: str | None = Field(default=None, max_length=48)  # one template, with its source files


def _templates(_ctx: CallContext, inp: TemplatesInput) -> dict[str, Any]:
    if inp.template:
        return templates.describe(templates.get(inp.template), files=True)
    return {"items": [templates.describe(t) for t in templates.catalog().values()]}


class StatementInput(_Input):
    statement: str = Field(min_length=1,max_length=1024)


class ProposalInput(_Input):
    proposal: str = Field(min_length=2, max_length=8192)
    extra_pools: str = Field(default="", max_length=1024)


class ImageInput(_Input):
    profile: str = Field(min_length=1, max_length=112)


class ChargeInput(_Input):
    environment: str = Field(min_length=1,max_length=48)
    month: str = Field(pattern=r"^\d{4}-\d{2}$")


class EndpointInput(_Input):
    tower: str = Field(max_length=256)
    collector: str = Field(default="", max_length=256)


class SettingsInput(_Input):
    kubespray_version: str = Field(min_length=1, max_length=32)


def _runner_settings(save: bool) -> Callable[[CallContext, Any], Any]:
    def run(ctx: CallContext, inp: Any) -> Any:
        if not runs.enabled():
            raise ServiceDisabled("Terraform runner disabled")
        with ctx.svc.store.state_connection() as db:
            if save:
                return runner_settings.save(db, ctx.project_id, inp.model_dump())
            return {**runner_settings.describe(db, ctx.project_id), **enrollment.endpoints(db, ctx.project_id),
                    "worker_image_ready": bool(enrollment.workload_image())}

    return run


# --- use cases: plugin-owned views (frame scripts) -----------------------------------------------


def _ui_script(filename: str) -> Callable[[CallContext, NoInput], dict[str, str]]:
    def run(_ctx: CallContext, _inp: NoInput) -> dict[str, str]:
        # a fixed reviewed artifact, pinned by the sha256 in the manifest; never a request-supplied path
        return {"script": (UI_DIR / filename).read_text(encoding="utf-8")}

    return run


# --- registry ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handler:
    input_model: type[BaseModel]
    run: Callable[[CallContext, Any], Any]
    steps: tuple[str, ...] = ()
    policy: Policy = Policy.ANY

    def __call__(self, ctx: CallContext, raw_input: Mapping[str, Any]) -> Any:
        """Check access, validate the input (a ``ValidationError`` is a ``ValueError``: 422), run it."""
        self.policy.check(ctx)
        return self.run(ctx, self.input_model.model_validate(dict(raw_input)))


_P = Policy.PROJECT

OPERATIONS: dict[str, Handler] = {
    # inventory
    "infra.list_machines": Handler(SiteFilterInput, _machines, ("list_machines",)),
    "infra.list_sites": Handler(NoInput, _sites, ("list_sites",)),
    "infra.register_site": Handler(RegisterSiteInput, _register_site, ("register_site",), Policy.GLOBAL),
    "infra.import_host": Handler(ImportHostInput, _import_host, ("record_machine",)),
    "infra.release_worker": Handler(ReleaseWorkerInput, _release_worker, (), Policy.SIGNED_PROJECT),
    "infra.allocate_machine": Handler(AllocateInput, _allocate, ("allocate_machine",)),
    "infra.sync_inventory": Handler(SiteInput, _sync_site, ("sync_site",)),
    "infra.destroy_machine": Handler(MachineRefInput, _destroy, ("retire_in_core", "forget_machine")),
    "infra.change_management_mode": Handler(ModeChangeInput, _change_mode, ("change_management_mode", "sync_core_api")),
    "infra.render_collector_profile": Handler(CollectorProfileInput, _collector_profile, ("render_collector_profile",)),
    "infra.scan_source": Handler(ScanInput, _scan, ("quarantine_scan",)),
    # cloud catalogs, credentials, environments (project-only)
    "infra.public_offers": Handler(RawInput, _public_offers, ("public_offers",)),
    "infra.compare_offers": Handler(RawInput, _cloud(lambda c, pid, d: c.compare(pid, d)), (), _P),
    "infra.provider_regions": Handler(RawInput, _cloud(lambda c, pid, d: c.account_info(pid, d, False)), (), _P),
    "infra.account_limits": Handler(RawInput, _cloud(lambda c, pid, d: c.account_info(pid, d, True)), (), _P),
    "infra.project_keys": Handler(NoInput, lambda c,_: {"items":c.cloud.vault.metadata(c.project_id)}, (), _P),
    "infra.group_keys": Handler(NoInput, group_profiles.lookup, (), Policy.SIGNED_PROJECT),
    "infra.group_challenge": Handler(NoInput, group_profiles.challenge, (), Policy.SIGNED_PROJECT),
    "infra.save_group_credentials": Handler(RawInput, group_profiles.save, (), Policy.SIGNED_PROJECT),
    "infra.credential_challenge": Handler(RawInput, _cloud(lambda c, pid, d: c.vault.envelope.challenge(pid)), (), _P),
    "infra.save_credentials": Handler(RawInput, _cloud(lambda c, pid, d: c.vault.save(pid, d)), (), _P),
    "infra.pool_offers": Handler(connection_pool.Requirements, connection_pool.offers, (), _P),
    "infra.sync_connection": Handler(connection_pool.Connection, connection_pool.sync, (), Policy.SIGNED_PROJECT),
    "infra.list_profiles": Handler(RawInput, _cloud(lambda c, pid, d: {"items": c.accounts(pid)}), (), _P),
    "infra.disconnect_profile": Handler(RawInput, _cloud(lambda c, pid, d: c.disconnect(pid, str(d["profile"]))), (), _P),
    "infra.estimate_costs": Handler(RawInput, _cloud(lambda c, pid, d: {"items": c.costs(pid)}), (), _P),
    "infra.refresh_catalog": Handler(RawInput, _cloud(lambda c, pid, d: c.refresh(pid, str(d["profile"]))), (), _P),
    "infra.list_server_types": Handler(
        RawInput,
        _cloud(lambda c, pid, d: {"items": c.types(pid, str(d.get("profile", "")), str(d.get("search", "")))}),
        (),
        _P,
    ),
    "infra.save_environment": Handler(
        RawInput, _cloud(lambda c, pid, d: c.save(pid, Environment.model_validate(d))), (), _P
    ),
    "infra.list_environments": Handler(RawInput, _cloud(lambda c, pid, d: {"items": c.environments(pid)}), (), _P),
    # Terraform state and runs
    "infra.list_states": Handler(NoInput, _states(False), (), _P),
    "infra.state_history": Handler(NoInput, _states(True), (), _P),
    **{op: Handler(RawInput, _tf_run(op), (), Policy.SIGNED_PROJECT) for op in sorted(runs.OPS)},
    # provisioning templates and the runner's settings
    "infra.snapshots": Handler(SnapshotInput, snapshots.catalog, (), _P),
    "infra.list_templates": Handler(TemplatesInput, _templates),
    "infra.set_endpoints": Handler(EndpointInput, enrollment.save, (), Policy.SIGNED_PROJECT),
    "infra.get_runner_settings": Handler(NoInput, _runner_settings(False), (), _P),
    "infra.save_runner_settings": Handler(SettingsInput, _runner_settings(True), (), Policy.SIGNED_PROJECT),
    # plugin-owned views
    "infra.draft_graph": Handler(workloads.DraftInput, resource_graph.draft_graph, (), _P),
    "infra.save_pipeline_defaults": Handler(pipeline_registry.SaveDefaults, pipeline_registry.save, (), Policy.SIGNED_PROJECT),
    "infra.ci_reports": Handler(NoInput, gitops.reports, (), _P),
    "infra.preview_pipeline": Handler(gitops.Preview, gitops.render, (), _P),
    "infra.sync_pipeline": Handler(NoInput, gitops.sync, (), Policy.SIGNED_PROJECT),
    "infra.publish_pipeline": Handler(gitops.Publish, gitops.publish, (), Policy.SIGNED_PROJECT),
    "infra.list_workloads": Handler(NoInput, workloads.catalog, (), _P),
    "infra.publish_workload": Handler(workloads.Publish, workloads.publish),
    "infra.save_design_draft": Handler(workloads.DraftInput, workloads.save_draft, (), Policy.SIGNED_PROJECT),
    "infra.workspace_ui": Handler(NoInput, _ui_script("workspace.js")),
    "infra.workspace": Handler(NoInput, workspace.snapshot, (), _P),
    "infra.import_charges": Handler(StatementInput, charges.import_statement, (), Policy.SIGNED_PROJECT),
    "infra.preview_design": Handler(ProposalInput, workspace.preview_design, (), _P),
    "infra.images": Handler(ImageInput, workspace.images, (), _P),
    "infra.provider_charges": Handler(ChargeInput, charges.refresh_cost, (), Policy.SIGNED_PROJECT),
    "infra.billing": Handler(NoInput, workspace.billing, (), _P),
    "infra.finops_report": Handler(NoInput, finops.build_finops_report, ("finops_report",), _P),
    "infra.sources": Handler(NoInput, lambda c, i: {"items": workspace.sources(c.project_id)}, (), _P),
    "infra.launch": Handler(RawInput, workspace.submit, (), Policy.SIGNED_PROJECT),
    "infra.releases": Handler(NoInput, lambda c, i: workspace.releases(), (), _P),
    "infra.prices_ui": Handler(NoInput, _ui_script("prices.js")),
    "infra.cloud_ui": Handler(NoInput, _ui_script("cloud.js")),
}

CAPABILITIES: dict[str, Handler] = {
    "infra.inventory.read": Handler(SiteFilterInput, _inventory),
    "infra.host.import": Handler(ImportHostInput, _import_host),
    "infra.machine.destroy": Handler(MachineRefInput, _destroy),
    "infra.collector.profile": Handler(CollectorProfileInput, _collector_profile),
    "infra.artifact.scan": Handler(ScanInput, _scan),
}


def registry_mismatches(manifest: Mapping[str, Any]) -> list[str]:
    """Where the manifest and the registry disagree (empty: every declaration has exactly one handler)."""
    problems: list[str] = []
    for kind, key, registry in (("operation", "operations", OPERATIONS), ("capability", "capabilities", CAPABILITIES)):
        declared = {entry["name"] for entry in manifest.get(key, [])}
        problems += [f"{kind} {name!r} is declared but has no handler" for name in sorted(declared - set(registry))]
        problems += [f"{kind} {name!r} has a handler but is not declared" for name in sorted(set(registry) - declared)]
    return problems
