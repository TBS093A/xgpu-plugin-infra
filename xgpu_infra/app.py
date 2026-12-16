"""FastAPI application for the out-of-process xgpu-infra plugin service (INF01, ADR A01/A03/A07).

A thin HTTP adapter: it authenticates the Core delegation token, resolves the project (and consumer
plugin) the call acts for, dispatches to the handler registry (``xgpu_infra.handlers``) and maps
domain errors to HTTP. The Terraform HTTP state backend and the runner's internal API are installed
by ``tfhttp`` / ``runs``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from xgpu_infra import __version__, gitops, runs, templates, tfhttp
from xgpu_infra.catalog import CatalogError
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
from xgpu_infra.domain import PLUGIN_ID, AllocationConflict, Consumer
from xgpu_infra.environments import ProjectCloud
from xgpu_infra.handlers import (
    CAPABILITIES,
    OPERATIONS,
    AccessDenied,
    CallContext,
    Handler,
    ServiceDisabled,
    registry_mismatches,
)
from xgpu_infra.observability import InfraTelemetry
from xgpu_infra.ports import (
    CoreApiError,
    CoreInventoryPort,
    CoreSyncUnavailableError,
    DisabledCoreInventoryAdapter,
    FakeCoreInventoryAdapter,
    HttpCoreInventoryAdapter,
)
from xgpu_infra.quarantine import QuarantineNotConfiguredError, QuarantinePathError
from xgpu_infra.refresh import Refresher
from xgpu_infra.service import (
    InfraInventoryService,
    MachineOwnershipError,
    ObserveOnlyProtectionError,
)
from xgpu_infra.store import InventoryStore, SqliteInventoryStore

MANIFEST_PATH = Path(__file__).resolve().parent.parent / "plugin.manifest.json"
logger = logging.getLogger(__name__)

# Consumer plugins may read the inventory allocated to them, and nothing else.
_CONSUMER_PLUGINS = {"xgpu-harness": Consumer.HARNESS, "xgpu-artex": Consumer.ARTEX}
_READ_SCOPES = {"infra:read", "infra:cloud-read"}


class OperationExecuteRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)
    operation_name: str = Field(min_length=3, max_length=128)
    input: dict[str, Any] = Field(default_factory=dict)


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def build_core_adapter() -> CoreInventoryPort:
    """The Core API when configured; the in-memory fake only in the explicit dev mode; else disabled.

    Never a silent fake: without a Core API, publication fails with 503 instead of reporting success
    for hosts that never reached Core.
    """
    core_url = (os.getenv("XGPU_CORE_URL") or "").strip()
    if core_url:
        return HttpCoreInventoryAdapter(core_url, os.getenv("XGPU_CORE_TOKEN", ""))
    if is_insecure_dev_mode():
        logger.warning("XGPU_CORE_URL is not set: inventory syncs go to an in-memory fake Core (dev mode)")
        return FakeCoreInventoryAdapter()
    logger.warning("XGPU_CORE_URL is not set: publishing hosts to Core is disabled")
    return DisabledCoreInventoryAdapter()


def build_store() -> InventoryStore:
    """PostgreSQL (``XGPU_INFRA_DSN``: inventory, catalogs, Terraform state and runs), else SQLite."""
    if dsn := (os.getenv("XGPU_INFRA_DSN") or "").strip():
        from xgpu_infra.postgres import PostgresInventoryStore

        return PostgresInventoryStore(dsn)
    db_path = (os.getenv("XGPU_INFRA_DB") or "").strip()
    if not db_path:
        logger.warning("Neither XGPU_INFRA_DSN nor XGPU_INFRA_DB is set: the inventory is lost on restart")
    return SqliteInventoryStore(db_path or ":memory:")


def build_default_service() -> InfraInventoryService:
    return InfraInventoryService(store=build_store(), core=build_core_adapter())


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


def _consumer_of(claims: DelegationClaims | None, required_scopes: tuple[str, ...], operation: str = "") -> Consumer | None:
    """The consumer plugin calling on its own behalf; inventory reads and own workload metadata only."""
    if claims is None or not claims.caller_plugin_id:
        return None
    consumer = _CONSUMER_PLUGINS.get(claims.caller_plugin_id)
    allowed = ("infra:cloud-write",) if operation == "infra.publish_workload" else ("infra:read",)
    if consumer is None or claims.project_id is None or tuple(required_scopes) != allowed:
        raise HTTPException(status_code=403, detail="Project-scoped inventory read required")
    return consumer


@contextmanager
def _domain_errors_as_http() -> Iterator[None]:
    """One mapping of domain errors to HTTP statuses for operations and capabilities alike."""
    try:
        yield
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ObserveOnlyProtectionError, MachineOwnershipError, AllocationConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CoreApiError as exc:
        # Core's own refusals (403/404/409/422) reach the caller as they are; anything else is a bad gateway
        status = exc.status_code if 400 <= exc.status_code < 500 else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except (CatalogError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=str(exc) or "Upstream provider unavailable") from exc
    except (QuarantineNotConfiguredError, CoreSyncUnavailableError, ServiceDisabled) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, QuarantinePathError) as exc:  # pydantic's ValidationError included
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _scopes_by_name(entries: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    return {entry["name"]: tuple(entry.get("required_scopes") or ()) for entry in entries}


def create_app(  # noqa: C901, PLR0915
    service: InfraInventoryService | None = None,
    *,
    delegation_secret: str | None = None,
    _defer_startup_check: bool = False,
) -> FastAPI:
    if not _defer_startup_check:
        require_delegation_secret_on_startup(delegation_secret)

    manifest_doc = load_manifest()
    mismatches = registry_mismatches(manifest_doc)
    if mismatches:
        raise RuntimeError("plugin.manifest.json and the handler registry disagree: " + "; ".join(mismatches))
    templates.catalog()  # a build without its provisioning templates (or with a broken one) refuses to start

    svc = service or build_default_service()
    cloud = ProjectCloud(svc.store)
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

    app = FastAPI(title=PLUGIN_ID, version=__version__, lifespan=_lifespan)
    telemetry.install(app)
    op_scopes = _scopes_by_name(manifest_doc.get("operations", []))
    cap_scopes = _scopes_by_name(manifest_doc.get("capabilities", []))
    app.state.infra_service = svc
    tfhttp.install(app, svc.store)
    gitops.install(app, svc.store)
    runs.install(app, svc)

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
            claims = verify_delegation_token(
                token,
                secret=secret,
                expected_audience=manifest_doc["id"],
                expected_project_id=project_id,
                required_scopes=required_scopes,
            )
        except DelegationAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        # optional allowlist of the people who may change infrastructure (reads stay open)
        writers = (os.getenv("XGPU_INFRA_WRITERS") or "").split()
        if writers and set(required_scopes) - _READ_SCOPES and claims.actor_id not in writers:
            raise HTTPException(status_code=403, detail="Infra operator required")
        return claims

    def _run(
        handler: Handler | None,
        name: str,
        scopes: Mapping[str, tuple[str, ...]],
        authorization: str | None,
        inp: dict[str, Any],
        request: Request,
    ) -> tuple[Handler, Any]:
        """Authenticate (before anything else, unknown names included), then run the handler."""
        requested = _optional_int(inp.get("project_id"), "project_id")
        required = scopes.get(name, ())
        claims = _enforce_delegation(authorization, required_scopes=required, project_id=requested)
        if handler is None:
            raise HTTPException(status_code=404, detail=f"Unknown operation or capability: {name}")
        ctx = CallContext(
            svc=svc,
            cloud=cloud,
            project_id=_scoped_project_id(claims, requested),
            consumer=_consumer_of(claims, required, name),
            signed=claims is not None,
            user_id=(int(claims.actor_id[5:]) if claims and claims.actor_type == "user"
                     and claims.actor_id.startswith("user:") and claims.actor_id[5:].isdigit() else None),
        )
        request.state.infra_operation = name  # labels the request's telemetry
        request.state.infra_project = ctx.project_id
        with _domain_errors_as_http():
            return handler, handler(ctx, inp)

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
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        name = body.operation_name
        request.state.infra_id = body.operation_id
        handler, output = _run(OPERATIONS.get(name), name, op_scopes, authorization, body.input or {}, request)
        return {
            "status": "SUCCEEDED",
            "progress": 1.0,
            "steps": [{"name": step, "status": "SUCCEEDED"} for step in handler.steps],
            "output": output,
        }

    @app.post("/capabilities/{capability_name}")
    def invoke_capability(
        capability_name: str,
        request: Request,
        payload: dict[str, Any] | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _, output = _run(
            CAPABILITIES.get(capability_name), capability_name, cap_scopes, authorization, payload or {}, request
        )
        return output

    return app


app = create_app(_defer_startup_check=True)
