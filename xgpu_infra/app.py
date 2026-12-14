"""FastAPI application for the out-of-process xgpu-infra plugin service (INF01, ADR A01/A03/A07).

A thin HTTP adapter: it authenticates the Core delegation token, resolves the project the call acts
in, dispatches to the handler registry (``xgpu_infra.handlers``) and maps domain errors to HTTP.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from xgpu_infra import __version__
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
from xgpu_infra.domain import PLUGIN_ID
from xgpu_infra.handlers import CAPABILITIES, OPERATIONS, Handler, registry_mismatches
from xgpu_infra.ports import (
    CoreApiError,
    CoreInventoryPort,
    CoreSyncUnavailableError,
    DisabledCoreInventoryAdapter,
    FakeCoreInventoryAdapter,
    HttpCoreInventoryAdapter,
    SqliteInventoryStore,
)
from xgpu_infra.quarantine import QuarantineNotConfiguredError, QuarantinePathError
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
    db_path = (os.getenv("XGPU_INFRA_DB") or "").strip()
    if not db_path:
        logger.warning("XGPU_INFRA_DB is not set: the inventory lives in memory and is lost on restart")
    return InfraInventoryService(store=SqliteInventoryStore(db_path or ":memory:"), core=build_core_adapter())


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
    except (ValueError, QuarantinePathError) as exc:  # pydantic's ValidationError included
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _scopes_by_name(entries: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    return {entry["name"]: tuple(entry.get("required_scopes") or ()) for entry in entries}


def create_app(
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

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        require_delegation_secret_on_startup(delegation_secret)
        yield

    app = FastAPI(title=PLUGIN_ID, version=__version__, lifespan=_lifespan)
    svc = service or build_default_service()
    op_scopes = _scopes_by_name(manifest_doc.get("operations", []))
    cap_scopes = _scopes_by_name(manifest_doc.get("capabilities", []))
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

    def _run(
        handler: Handler | None,
        name: str,
        scopes: Mapping[str, tuple[str, ...]],
        authorization: str | None,
        inp: dict[str, Any],
    ) -> tuple[Handler, Any]:
        """Authenticate (before anything else, unknown names included), then run the handler."""
        requested = _optional_int(inp.get("project_id"), "project_id")
        claims = _enforce_delegation(authorization, required_scopes=scopes.get(name, ()), project_id=requested)
        if handler is None:
            raise HTTPException(status_code=404, detail=f"Unknown operation or capability: {name}")
        with _domain_errors_as_http():
            return handler, handler(svc, inp, _scoped_project_id(claims, requested))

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
        name = body.operation_name
        handler, output = _run(OPERATIONS.get(name), name, op_scopes, authorization, body.input or {})
        return {
            "status": "SUCCEEDED",
            "progress": 1.0,
            "steps": [{"name": step, "status": "SUCCEEDED"} for step in handler.steps],
            "output": output,
        }

    @app.post("/capabilities/{capability_name}")
    def invoke_capability(
        capability_name: str,
        payload: dict[str, Any] | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _, output = _run(CAPABILITIES.get(capability_name), capability_name, cap_scopes, authorization, payload or {})
        return output

    return app


app = create_app(_defer_startup_check=True)
