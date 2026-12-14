"""FastAPI application for the out-of-process xgpu-infra plugin service (INF01, ADR A01/A03/A07)."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from xgpu_infra import __version__, runs, tfhttp, tfstate
from xgpu_infra.catalog import CatalogError
from xgpu_infra.collectors import (
    CollectorProfileRequest,
    TargetKind,
    render_collector_profile,
)
from xgpu_infra.delegation import (
    DelegationAuthError,
    extract_bearer_token,
    is_delegation_secret_required,
    require_delegation_secret_on_startup,
    resolve_delegation_secret,
    verify_delegation_token,
)
from xgpu_infra.domain import AllocationConflict, Consumer, ManagementMode
from xgpu_infra.environments import Environment, ProjectCloud
from xgpu_infra.observability import InfraTelemetry
from xgpu_infra.ports import (
    CoreUnavailable,
    HttpCoreInventoryAdapter,
    InventoryStore,
    SqliteInventoryStore,
)
from xgpu_infra.refresh import Refresher
from xgpu_infra.service import InfraInventoryService, ObserveOnlyProtectionError

MANIFEST_PATH = Path(__file__).resolve().parent.parent / "plugin.manifest.json"


UI_SCRIPTS = {"infra.prices_ui": "prices.js", "infra.cloud_ui": "cloud.js"}

CLOUD_OPERATIONS = {
    "infra.compare_offers": lambda c, pid, data: c.compare(pid, data),
    "infra.provider_regions": lambda c, pid, data: c.account_info(pid, data, False),
    "infra.account_limits": lambda c, pid, data: c.account_info(pid, data, True),
    "infra.credential_challenge": lambda c, pid, data: c.vault.envelope.challenge(pid),
    "infra.save_credentials": lambda c, pid, data: c.vault.save(pid, data),
    "infra.list_profiles": lambda c, pid, data: {"items": c.accounts(pid)},
    "infra.disconnect_profile": lambda c, pid, data: c.disconnect(pid, str(data["profile"])),
    "infra.estimate_costs": lambda c, pid, data: {"items": c.costs(pid)},
    "infra.refresh_catalog": lambda c, pid, data: c.refresh(pid, str(data["profile"])),
    "infra.list_server_types": lambda c, pid, data: {
        "items": c.types(pid, str(data.get("profile", "")), str(data.get("search", "")))
    },
    "infra.save_environment": lambda c, pid, data: c.save(pid, Environment.model_validate(data)),
    "infra.list_environments": lambda c, pid, data: {"items": c.environments(pid)},
}


class OperationExecuteRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)
    operation_name: str = Field(min_length=3, max_length=128)
    input: dict[str, Any] = Field(default_factory=dict)


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _collector(data: dict[str, Any], pid: int | None) -> dict[str, Any]:
    try:
        return render_collector_profile(CollectorProfileRequest(
            target_kind=TargetKind(data["target_kind"]),
            site=data["site"],
            otlp_gateway_endpoint=data["otlp_gateway_endpoint"],
            project_id=pid,
            server_id=int(data["server_id"]) if data.get("server_id") is not None else None,
            has_nvidia_gpu=bool(data.get("has_nvidia_gpu", False)),
            bearer_auth=bool(data.get("bearer_auth", False)),
            scrape_interval_seconds=int(data.get("scrape_interval_seconds", 15)),
            buffer_max_mb=int(data.get("buffer_max_mb", 128)),
        ))
    except (TypeError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail="Invalid collector settings") from exc


def build_default_service() -> InfraInventoryService:
    db_path = os.getenv("XGPU_INFRA_DB", ":memory:")
    core_url = os.getenv("XGPU_CORE_URL")
    core_token = os.getenv("XGPU_CORE_TOKEN", "")
    store: InventoryStore
    if dsn := os.getenv("XGPU_INFRA_DSN"):
        from xgpu_infra.postgres import PostgresInventoryStore

        store = PostgresInventoryStore(dsn)
    else:
        store = SqliteInventoryStore(db_path)
    core = HttpCoreInventoryAdapter(core_url or "", core_token)
    return InfraInventoryService(store=store, core=core)


def create_app(
    service: InfraInventoryService | None = None,
    *,
    delegation_secret: str | None = None,
    _defer_startup_check: bool = False,
) -> FastAPI:
    if not _defer_startup_check:
        require_delegation_secret_on_startup(delegation_secret)

    telemetry = InfraTelemetry()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        require_delegation_secret_on_startup(delegation_secret)
        telemetry.start()
        refresher = Refresher(cloud)
        if os.getenv("XGPU_CLOUD_AUTO_REFRESH") == "1":
            refresher.start()
        try:
            yield
        finally:
            refresher.close()
            telemetry.shutdown()

    app = FastAPI(title="xgpu-infra", version=__version__, lifespan=_lifespan)
    telemetry.install(app)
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
    tfhttp.install(app, svc.store)
    runs.install(app, svc.store)
    cloud = ProjectCloud(svc.store)

    @app.exception_handler(AllocationConflict)
    def allocation_conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(CoreUnavailable)
    @app.exception_handler(httpx.HTTPError)
    def sync_error(request, exc):
        detail = "Core inventory sync unavailable"
        if isinstance(exc, httpx.HTTPStatusError):
            detail = f"Core rejected host import (HTTP {exc.response.status_code})"
        return JSONResponse(status_code=502, content={"detail": detail})

    def _import_host(data: dict[str, Any], pid: int | None):
        try:
            return svc.import_host(
                external_uid=str(data["external_uid"]).strip(),
                name=str(data["name"]).strip(),
                site=str(data["site"]).strip(),
                owner_project_id=pid,
                pool_id=data.get("pool_id"),
                management_mode=ManagementMode(str(data.get("management_mode", "observe-only"))),
                online=bool(data.get("online", False)),
                address=data.get("address"),
                gpu=data.get("gpu"),
                cpu=data.get("cpu"),
                ram=str(data.get("ram", "0")),
                labels=data.get("labels"),
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _enforce_delegation(
        authorization: str | None,
        *,
        required_scopes: tuple[str, ...],
        project_id: int | None = None,
    ) -> tuple[int | None, Consumer | None]:
        secret = resolve_delegation_secret(delegation_secret)
        if secret is None:
            if is_delegation_secret_required():
                raise HTTPException(status_code=503, detail="Delegation secret is required in production")
            return project_id, None
        token = extract_bearer_token(authorization)
        if not token:
            raise HTTPException(status_code=401, detail="Missing Bearer delegation token")
        try:
            claims = verify_delegation_token(
                token,
                secret=secret,
                expected_audience=manifest_doc["id"],
                expected_project_id=project_id,
                required_scopes=required_scopes,
            )
            writers = os.getenv("XGPU_INFRA_WRITERS", "").split()
            if writers and set(required_scopes) - {"infra:read", "infra:cloud-read"} and claims.actor_id not in writers:
                raise HTTPException(status_code=403, detail="Infra operator required")
            consumer = None
            if claims.caller_plugin_id:
                consumer = {"xgpu-harness": Consumer.HARNESS, "xgpu-artex": Consumer.ARTEX}.get(
                    claims.caller_plugin_id
                )
                if consumer is None or claims.project_id is None or required_scopes != ("infra:read",):
                    raise HTTPException(status_code=403, detail="Project-scoped inventory read required")
            return claims.project_id, consumer
        except DelegationAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "plugin_id": "xgpu-infra", "version": __version__}

    @app.get("/manifest")
    def manifest() -> dict[str, Any]:
        return load_manifest()

    @app.post("/operations/execute")
    def execute_operation(
        body: OperationExecuteRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        op = body.operation_name
        inp = body.input or {}
        pid = int(inp["project_id"]) if inp.get("project_id") is not None else None
        pid, consumer = _enforce_delegation(authorization, required_scopes=op_scopes.get(op, ()), project_id=pid)
        if op in op_scopes:
            request.state.infra_operation = op
            request.state.infra_project = pid
            request.state.infra_id = body.operation_id
        try:
            if op in UI_SCRIPTS:
                script = (MANIFEST_PATH.parent / "ui" / UI_SCRIPTS[op]).read_text(encoding="utf-8")
                return {"status": "SUCCEEDED", "progress": 1.0, "output": {"script": script}}
            if op == "infra.public_offers":
                try:
                    result = cloud.offers(**{k: v for k, v in inp.items() if k != "project_id"})
                except ValidationError as exc:
                    raise HTTPException(status_code=422, detail="Invalid comparison filters") from exc
                return {"status": "SUCCEEDED", "progress": 1.0, "output": result}
            if op in runs.OPS:
                if not pid or pid < 1 or consumer is not None or not op_scopes.get(op) or not resolve_delegation_secret(delegation_secret):
                    raise HTTPException(403, "Signed project delegation required")
                output = runs.operation(svc.store, op, pid, inp)
                return {"status": "SUCCEEDED", "progress": 1.0, "output": output}
            if op in {"infra.list_states", "infra.state_history"}:
                if not pid or pid < 1 or consumer is not None:
                    raise HTTPException(403, "Choose a Core project")
                if not os.getenv("XGPU_TF_CONFIG_FILE"):
                    raise HTTPException(503, "Terraform storage is disabled")
                output = tfstate.metadata(svc.store.state_connection, pid, op == "infra.state_history")
                return {"status": "SUCCEEDED", "progress": 1.0, "output": output}
            if op in CLOUD_OPERATIONS:
                if pid is None or pid <= 0 or consumer is not None:
                    raise HTTPException(status_code=403, detail="Choose a Core project")
                data = {k: v for k, v in inp.items() if k != "project_id"}
                try:
                    output = CLOUD_OPERATIONS[op](cloud, pid, data)
                except CatalogError as exc:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
                except ValidationError as exc:
                    err = exc.errors(include_input=False)[0]
                    field = ".".join(map(str, err["loc"]))
                    raise HTTPException(status_code=422, detail=f"{field}: {err['msg']}") from exc
                return {"status": "SUCCEEDED", "progress": 1.0, "output": output}

            if op == "infra.allocate_machine":
                output = svc.allocate(
                    str(inp["external_uid"]), Consumer(inp["consumer"]),
                    revision=int(inp["resource_version"]), project_id=pid,
                    drained=inp.get("drained") is True,
                )
                return {"status": "SUCCEEDED", "progress": 1.0, "output": {"machine": output}}

            if op == "infra.list_sites":
                return {"status": "SUCCEEDED", "progress": 1.0, "output": {"items": svc.list_sites(pid, consumer=consumer)}}

            if op == "infra.register_site":
                if pid is not None:
                    raise HTTPException(status_code=403, detail="Sites are global")
                name = str(inp["name"]).strip()
                if not 1 <= len(name) <= 128:
                    raise ValueError("Site name must contain 1 to 128 characters")
                site = svc.register_site(
                    name,
                    location=inp.get("location") or "local-lab",
                    region=inp.get("region") or "local",
                    description=inp.get("description") or "",
                )
                return {"status": "SUCCEEDED", "progress": 1.0, "output": {"site": site.to_dict()}}

            if op == "infra.list_machines":
                items = svc.list_machines(site=inp.get("site"), project_id=pid, consumer=consumer)
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [{"name": "list_machines", "status": "SUCCEEDED"}],
                    # the counts feed the dashboard section's stat cards (manifest ui)
                    "output": {
                        "items": items,
                        "site_count": len({m.get("site") for m in items}),
                        "online_count": sum(1 for m in items if m.get("online")),
                    },
                }

            if op == "infra.import_host":
                machine, created = _import_host(inp, pid)
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [
                        {"name": "record_machine", "status": "SUCCEEDED"},
                    ],
                    "output": {"created": created, "machine": machine.to_dict()},
                }

            if op == "infra.sync_inventory":
                summary = svc.sync_site(str(inp["site"]), project_id=pid)
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [{"name": "sync_site", "status": "SUCCEEDED"}],
                    "output": summary,
                }

            if op == "infra.destroy_machine":
                result = svc.destroy_machine(str(inp["external_uid"]), project_id=pid)
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [{"name": "destroy_machine", "status": "SUCCEEDED"}],
                    "output": result,
                }

            if op == "infra.render_collector_profile":
                profile = _collector(inp, pid)
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [{"name": "render_collector_profile", "status": "SUCCEEDED"}],
                    "output": profile,
                }
            if op == "infra.scan_source":
                from xgpu_infra.quarantine import (
                    ArtifactKind,
                    QuarantineScanRequest,
                    run_quarantine_scan,
                )

                report = run_quarantine_scan(
                    QuarantineScanRequest(
                        repo_url=str(inp["repo_url"]),
                        commit_sha=str(inp["commit_sha"]),
                        quarantine_dir=str(inp["quarantine_dir"]),
                        artifact_kind=ArtifactKind(str(inp.get("artifact_kind", "repo"))),
                        adapter_version=str(inp.get("adapter_version", "1.0.0")),
                        runtime_profile=str(inp.get("runtime_profile", "untrusted_workload")),
                    )
                )
                return {
                    "status": "SUCCEEDED",
                    "progress": 1.0,
                    "steps": [{"name": "quarantine_scan", "status": "SUCCEEDED"}],
                    "output": report.to_dict(),
                }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ObserveOnlyProtectionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        raise HTTPException(status_code=404, detail=f"Unsupported operation: {op}")

    @app.post("/capabilities/{capability_name}")
    def invoke_capability(
        capability_name: str,
        request: Request,
        payload: dict[str, Any] | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = payload or {}
        pid = int(body["project_id"]) if body.get("project_id") is not None else None
        pid, consumer = _enforce_delegation(
            authorization,
            required_scopes=cap_scopes.get(capability_name, ()),
            project_id=pid,
        )
        if capability_name in cap_scopes:
            request.state.infra_operation = capability_name
            request.state.infra_project = pid
        if capability_name == "infra.inventory.read":
            return {
                "sites": svc.list_sites(pid, consumer=consumer),
                "machines": svc.list_machines(site=body.get("site"), project_id=pid, consumer=consumer),
            }
        if capability_name == "infra.collector.profile":
            return _collector(body, pid)
        if capability_name == "infra.artifact.scan":
            from xgpu_infra.quarantine import (
                ArtifactKind,
                QuarantineScanRequest,
                run_quarantine_scan,
            )

            try:
                report = run_quarantine_scan(
                    QuarantineScanRequest(
                        repo_url=str(body["repo_url"]),
                        commit_sha=str(body["commit_sha"]),
                        quarantine_dir=str(body["quarantine_dir"]),
                        artifact_kind=ArtifactKind(str(body.get("artifact_kind", "repo"))),
                        adapter_version=str(body.get("adapter_version", "1.0.0")),
                        runtime_profile=str(body.get("runtime_profile", "untrusted_workload")),
                    )
                )
                return report.to_dict()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if capability_name == "infra.host.import":
            machine, created = _import_host(body, pid)
            return {"created": created, "machine": machine.to_dict()}
        if capability_name == "infra.machine.destroy":
            try:
                return svc.destroy_machine(str(body["external_uid"]), project_id=pid)
            except ObserveOnlyProtectionError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=404, detail=f"Unknown capability: {capability_name}")

    return app


app = create_app(_defer_startup_check=True)
