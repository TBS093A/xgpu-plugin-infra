"""The Core API port of xgpu-infra and its adapters (ADR A05: Core is reached only through its API).

The inventory store port lives in ``xgpu_infra.store``; it is re-exported here for existing imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from xgpu_infra.domain import Machine, ManagementMode
from xgpu_infra.store import InventoryStore, SqliteInventoryStore

__all__ = [
    "CoreApiError",
    "CoreImportResult",
    "CoreInventoryPort",
    "CoreRetireResult",
    "CoreSyncUnavailableError",
    "CoreUnavailable",
    "DisabledCoreInventoryAdapter",
    "FakeCoreInventoryAdapter",
    "HttpCoreInventoryAdapter",
    "InventoryStore",
    "SqliteInventoryStore",
]


@dataclass(frozen=True)
class CoreImportResult:
    created: bool
    server_id: int
    management_mode: str
    agent_token_issued: bool = False
    agent_token: str | None = field(default=None, repr=False, compare=False)
    lifecycle: str | None = None  # Core's lifecycle_state of the server after the import


@dataclass(frozen=True)
class CoreRetireResult:
    retired: bool  # False: Core is still draining the host's work; retire again later
    remaining_attempts: int = 0


class CoreSyncUnavailableError(RuntimeError):
    """Raised when inventory would be synced to Core but no Core API is configured."""


CoreUnavailable = CoreSyncUnavailableError  # the name the cloud-catalog modules use


class CoreApiError(RuntimeError):
    """Core refused or failed a request; ``status_code`` is Core's (or 502 when unreachable)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code


class CoreInventoryPort(Protocol):
    """Versioned Core API boundary — xgpu-infra NEVER writes directly to Core PG tables (ADR A05)."""

    # "core-api" (a real Core), "fake" (in-memory, development and tests) or "disabled"
    sync_mode: str

    def import_host(self, machine: Machine) -> CoreImportResult: ...

    def retire_host(self, machine: Machine) -> CoreRetireResult: ...


_NOT_CONFIGURED = "Core inventory sync is not configured: set XGPU_CORE_URL and XGPU_CORE_TOKEN"


class DisabledCoreInventoryAdapter:
    """No Core API configured: refuse to sync instead of pretending that it worked (fail closed)."""

    sync_mode = "disabled"

    def import_host(self, machine: Machine) -> CoreImportResult:
        raise CoreSyncUnavailableError(_NOT_CONFIGURED)

    def retire_host(self, machine: Machine) -> CoreRetireResult:
        raise CoreSyncUnavailableError(_NOT_CONFIGURED)


class HttpCoreInventoryAdapter:
    """Calls XGPU Core ``POST /compute/v1/import-host`` using a scoped service-account token."""

    sync_mode = "core-api"

    def __init__(self, core_base_url: str, bearer_token: str, timeout_seconds: float = 10.0) -> None:
        if not bearer_token.strip():
            raise ValueError("XGPU_CORE_TOKEN must be set together with XGPU_CORE_URL")
        self.core_base_url = core_base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.timeout_seconds = timeout_seconds

    def _post(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        try:
            resp = httpx.post(
                f"{self.core_base_url}{path}",
                json=payload,
                headers={"Authorization": f"Bearer {self.bearer_token}"},
                timeout=self.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise CoreApiError(502, f"Core API unreachable: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            try:
                detail = str(resp.json().get("detail", resp.text))
            except ValueError:
                detail = resp.text
            raise CoreApiError(resp.status_code, f"Core API {path}: {detail[:300]}")
        return resp

    def import_host(self, machine: Machine) -> CoreImportResult:
        body = self._post("/compute/v1/import-host", machine.to_core_import_payload()).json()
        return CoreImportResult(
            created=bool(body["created"]),
            server_id=int(body["server"]["id"]),
            management_mode=str(body["server"]["management_mode"]),
            agent_token=body.get("agent_token"),
            agent_token_issued=body.get("agent_token") is not None,
            lifecycle=body["server"].get("lifecycle_state"),
        )

    def retire_host(self, machine: Machine) -> CoreRetireResult:
        try:
            body = self._post("/compute/v1/retire-host", machine.to_core_retire_payload()).json()
        except CoreApiError as exc:
            if exc.status_code == 404:  # Core no longer knows the host: nothing left to retire
                return CoreRetireResult(retired=True)
            raise
        return CoreRetireResult(retired=bool(body["retired"]), remaining_attempts=int(body["remaining_attempts"]))


class FakeCoreInventoryAdapter:
    """Deterministic in-memory Core API stub for unit/contract testing."""

    sync_mode = "fake"

    def __init__(self) -> None:
        self._by_uid: dict[str, dict[str, Any]] = {}
        self._next_id = 1
        self.calls: list[dict[str, Any]] = []
        # attempts still running per external_uid: a retire drains them before it succeeds
        self.running_attempts: dict[str, int] = {}

    def retire_host(self, machine: Machine) -> CoreRetireResult:
        self.calls.append(machine.to_core_retire_payload())
        remaining = self.running_attempts.get(machine.external_uid, 0)
        if remaining:
            return CoreRetireResult(retired=False, remaining_attempts=remaining)
        self._by_uid.pop(machine.external_uid, None)
        return CoreRetireResult(retired=True)

    def import_host(self, machine: Machine) -> CoreImportResult:
        payload = machine.to_core_import_payload()
        self.calls.append(payload)
        existing = self._by_uid.get(machine.external_uid)
        created = existing is None
        if created:
            sid = self._next_id
            self._next_id += 1
        else:
            sid = existing["id"]
        self._by_uid[machine.external_uid] = {"id": sid, **payload}
        observe_only = machine.management_mode == ManagementMode.OBSERVE_ONLY
        return CoreImportResult(
            created=created,
            server_id=sid,
            management_mode=machine.management_mode.value,
            agent_token_issued=created and not observe_only,
            lifecycle="CORDONED" if observe_only else "SCHEDULABLE",
        )
