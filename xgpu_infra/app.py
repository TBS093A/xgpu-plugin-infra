"""FastAPI application for the out-of-process xgpu-infra plugin service (INF01, ADR A01/A03/A07)."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from xgpu_infra import __version__
from xgpu_infra.collectors import (
    CollectorProfileRequest,
    TargetKind,
    render_collector_profile,
)
from xgpu_infra.delegation import (
    DelegationAuthError,
    DelegationClaims,
    extract_bearer_token,
    is_delegation_secret_required,
    is_insecure_dev_mode,
    require_delegation_secret_on_startup,
    resolve_delegation_secret,
    verify_delegation_token,
)
from xgpu_infra.domain import PLUGIN_ID, ManagementMode
from xgpu_infra.ports import (
    CoreApiError,
    CoreInventoryPort,
    CoreSyncUnavailableError,
    DisabledCoreInventoryAdapter,
    FakeCoreInventoryAdapter,
    HttpCoreInventoryAdapter,
    InventoryStore,
    SqliteInventoryStore,
)
from xgpu_infra.quarantine import (
    ArtifactKind,
    QuarantineNotConfiguredError,
    QuarantinePathError,
    QuarantineScanRequest,
    resolve_quarantine_dir,
    run_quarantine_scan,
)
from xgpu_infra.service import (
    InfraInventoryService,
    MachineDrainingError,
    MachineOwnershipError,
    ObserveOnlyProtectionError,
)

MANIFEST_PATH = Path(__file__).resolve().parent.parent / "plugin.manifest.json"
logger = logging.getLogger(__name__)


class OperationExecuteRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)
    operation_name: str = Field(min_length=3, max_length=128)
    input: dict[str, Any] = Field(default_factory=dict)


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def build_core_adapter() -> CoreInventoryPort:
    """The Core API when configured; the in-memory fake only in the explicit dev mode; else disabled.

    Never a silent fake: without a Core API, imports and syncs fail with 503 instead of
    reporting success for hosts that never reached Core.
    """
    core_url = (os.getenv("XGPU_CORE_URL") or "").strip()
    if core_url:
        return HttpCoreInventoryAdapter(core_url, os.getenv("XGPU_CORE_TOKEN", ""))
    if is_insecure_dev_mode():
        logger.warning("XGPU_CORE_URL is not set: inventory syncs go to an in-memory fake Core (dev mode)")
        return FakeCoreInventoryAdapter()
    logger.warning("XGPU_CORE_URL is not set: host import and inventory sync are disabled")
    return DisabledCoreInventoryAdapter()


def build_default_service() -> InfraInventoryService:
    store: InventoryStore = SqliteInventoryStore(os.getenv("XGPU_INFRA_DB", ":memory:"))
    return InfraInventoryService(store=store, core=build_core_adapter())


def _optional_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} must be an integer") from exc


def _scoped_project_id(claims: DelegationClaims | None, requested: int | None) -> int | None:
    """The project a call acts in: the delegation token's, when it names one.

    A token pinned to a project scopes every read and write to it, whether or not the input repeats
    ``project_id`` (a different one is already refused by the token verification).
    """
    if claims is not None and claims.project_id is not None:
        return int(claims.project_id)
    return requested


def _collector_request(inp: dict[str, Any], project_id: int | None) -> CollectorProfileRequest:
    return CollectorProfileRequest(
        target_kind=TargetKind(str(inp["target_kind"])),
        site=str(inp["site"]),
        otlp_gateway_endpoint=str(inp["otlp_gateway_endpoint"]),
        project_id=project_id,
        has_nvidia_gpu=bool(inp.get("has_nvidia_gpu", False)),
        scrape_interval_seconds=int(inp.get("scrape_interval_seconds", 15)),
        buffer_max_mb=int(inp.get("buffer_max_mb", 256)),
    )


def _scan_request(inp: dict[str, Any]) -> QuarantineScanRequest:
    return QuarantineScanRequest(
        repo_url=str(inp["repo_url"]),
        commit_sha=str(inp["commit_sha"]),
        quarantine_dir=str(resolve_quarantine_dir(str(inp["quarantine_dir"]))),
        artifact_kind=ArtifactKind(str(inp.get("artifact_kind", "repo"))),
        adapter_version=str(inp.get("adapter_version", "1.0.0")),
        runtime_profile=str(inp.get("runtime_profile", "untrusted_workload")),
    )


def _import_host(svc: InfraInventoryService, inp: dict[str, Any], project_id: int | None) -> dict[str, Any]:
    machine, created = svc.import_host(
        external_uid=str(inp["external_uid"]),
        name=str(inp["name"]),
        site=str(inp["site"]),
        owner_project_id=project_id,
        pool_id=_optional_int(inp.get("pool_id"), "pool_id"),
        management_mode=ManagementMode(str(inp.get("management_mode", "observe-only"))),
        online=bool(inp.get("online", True)),
        address=inp.get("address"),
        gpu=inp.get("gpu"),
        cpu=inp.get("cpu"),
        ram=str(inp.get("ram", "0")),
        labels=inp.get("labels"),
    )
    return {"created": created, "machine": machine.to_dict()}


@contextmanager
def _domain_errors_as_http() -> Iterator[None]:
    """One mapping of domain errors to HTTP statuses for operations and capabilities alike."""
    try:
        yield
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ObserveOnlyProtectionError, MachineOwnershipError, MachineDrainingError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CoreApiError as exc:
        # Core's own refusals (403/404/409/422) reach the caller as they are; anything else is a bad gateway
        status = exc.status_code if 400 <= exc.status_code < 500 else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except (QuarantineNotConfiguredError, CoreSyncUnavailableError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, QuarantinePathError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _succeeded(step: str, output: Any, *steps: str) -> dict[str, Any]:
    return {
        "status": "SUCCEEDED",
        "progress": 1.0,
        "steps": [{"name": name, "status": "SUCCEEDED"} for name in (step, *steps)],
        "output": output,
    }


def create_app(
    service: InfraInventoryService | None = None,
    *,
    delegation_secret: str | None = None,
    _defer_startup_check: bool = False,
) -> FastAPI:
    if not _defer_startup_check:
        require_delegation_secret_on_startup(delegation_secret)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        require_delegation_secret_on_startup(delegation_secret)
        yield

    app = FastAPI(title=PLUGIN_ID, version=__version__, lifespan=_lifespan)
    svc = service or build_default_service()
    manifest_doc = load_manifest()
    op_scopes = {
        op["name"]: tuple(op.get("required_scopes") or ())
        for op in manifest_doc.get("operations", [])
    }
    cap_scopes = {
        cap["name"]: tuple(cap.get("required_scopes") or ())
        for cap in manifest_doc.get("capabilities", [])
    }
    app.state.infra_service = svc

    def _enforce_delegation(
        authorization: str | None,
        *,
        required_scopes: tuple[str, ...],
        project_id: int | None = None,
    ) -> DelegationClaims | None:
        """Verify the Core delegation token; ``None`` only in the explicit insecure dev mode."""
        secret = resolve_delegation_secret(delegation_secret)
        if secret is None:
            if is_delegation_secret_required():
                raise HTTPException(status_code=503, detail="Delegation secret is required in production")
            return None
        token = extract_bearer_token(authorization)
        if not token:
            raise HTTPException(status_code=401, detail="Missing Bearer delegation token")
        try:
            return verify_delegation_token(
                token,
                secret=secret,
                expected_audience=manifest_doc["id"],
                expected_project_id=project_id,
                required_scopes=required_scopes,
            )
        except DelegationAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    def _authorize(
        authorization: str | None, required_scopes: tuple[str, ...], inp: dict[str, Any]
    ) -> int | None:
        """Authenticate the call and return the project it is scoped to (None: unscoped)."""
        requested = _optional_int(inp.get("project_id"), "project_id")
        claims = _enforce_delegation(authorization, required_scopes=required_scopes, project_id=requested)
        return _scoped_project_id(claims, requested)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "plugin_id": PLUGIN_ID,
            "version": __version__,
            "core_sync": getattr(svc.core, "sync_mode", "custom"),
        }

    @app.get("/manifest")
    def manifest() -> dict[str, Any]:
        return load_manifest()

    @app.post("/operations/execute")
    def execute_operation(
        body: OperationExecuteRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        op = body.operation_name
        inp = body.input or {}
        pid = _authorize(authorization, op_scopes.get(op, ()), inp)
        with _domain_errors_as_http():
            if op == "infra.list_machines":
                items = svc.list_machines(site=inp.get("site"), project_id=pid)
                # the counts feed the dashboard section's stat cards (manifest ui)
                return _succeeded(
                    "list_machines",
                    {
                        "items": items,
                        "site_count": len({m.get("site") for m in items}),
                        "online_count": sum(1 for m in items if m.get("online")),
                    },
                )
            if op == "infra.import_host":
                return _succeeded("record_machine", _import_host(svc, inp, pid), "sync_core_api")
            if op == "infra.sync_inventory":
                return _succeeded("sync_site", svc.sync_site(str(inp["site"]), project_id=pid))
            if op == "infra.destroy_machine":
                return _succeeded(
                    "retire_in_core", svc.destroy_machine(str(inp["external_uid"]), project_id=pid), "forget_machine"
                )
            if op == "infra.change_management_mode":
                mode = ManagementMode(str(inp["management_mode"]))
                result = svc.change_management_mode(str(inp["external_uid"]), mode, project_id=pid)
                return _succeeded("change_management_mode", result, "sync_core_api")
            if op == "infra.render_collector_profile":
                return _succeeded("render_collector_profile", render_collector_profile(_collector_request(inp, pid)))
            if op == "infra.scan_source":
                return _succeeded("quarantine_scan", run_quarantine_scan(_scan_request(inp)).to_dict())
        raise HTTPException(status_code=404, detail=f"Unsupported operation: {op}")

    @app.post("/capabilities/{capability_name}")
    def invoke_capability(
        capability_name: str,
        payload: dict[str, Any] | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = payload or {}
        pid = _authorize(authorization, cap_scopes.get(capability_name, ()), body)
        with _domain_errors_as_http():
            if capability_name == "infra.inventory.read":
                return {
                    "sites": svc.list_sites(project_id=pid),
                    "machines": svc.list_machines(site=body.get("site"), project_id=pid),
                }
            if capability_name == "infra.collector.profile":
                return render_collector_profile(_collector_request(body, pid))
            if capability_name == "infra.artifact.scan":
                return run_quarantine_scan(_scan_request(body)).to_dict()
            if capability_name == "infra.host.import":
                return _import_host(svc, body, pid)
            if capability_name == "infra.machine.destroy":
                return svc.destroy_machine(str(body["external_uid"]), project_id=pid)
        raise HTTPException(status_code=404, detail=f"Unknown capability: {capability_name}")

    return app


app = create_app(_defer_startup_check=True)
