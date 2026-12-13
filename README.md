# xgpu-plugin-infra

Out-of-process infrastructure integration plugin for **XGPU** (ADR A01, A05, A07; Stage E2 `INF01`).

## Responsibilities & Boundaries

- Owns `Site` / `Location` and `Machine` inventory in its own durable plugin store (PostgreSQL or SQLite).
- Syncs discovered hosts into XGPU Core **exclusively** through the versioned Core API `POST /compute/v1/import-host` — never writes directly to Core PostgreSQL tables.
- Supports graduated `ManagementMode`:
  - `observe-only`: discovers & syncs host inventory/freshness without installing an agent, without taking ownership into Terraform, and strictly refuses `infra.destroy_machine` (`409 Conflict`).
  - `execution`: agent runs workloads while host lifecycle remains external.
  - `managed`: records management intent. The inventory operations do not provision, stop or decommission physical hosts.
- Exposes PLG01-compliant `plugin.manifest.json`, `GET /health`, `GET /manifest`, `POST /operations/execute`, and `POST /capabilities/{name}`.

## Delegation (fail-closed)

- `XGPU_DELEGATION_SECRET` is **required**: the plugin refuses to start without it. It must equal `XGPU_DELEGATION_SECRET` of XGPU Core (a key used only for delegation, never Core's `SECRET_KEY`).
- `XGPU_PLUGIN_INSECURE_DEV_MODE=true` skips token verification for local development only; it is ignored when `XGPU_ENV=production`.

## Deployment with Core

1. Run `psql -f provision.sql` in the XGPU database once as its administrator, with a generated `INFRA_PASSWORD` environment variable. Infra connects as the new non-superuser role. It applies versioned DDL in `xgpu_infra/postgres.py` on startup, scoped to schema `xgpu_infra`.
2. Create a private env file outside the repository (mode 0600). Set `XGPU_INFRA_DSN=postgresql://xgpu_infra:<encoded-password>@postgres:5432/xgpu`, `XGPU_CORE_TOKEN` (Bearer credential with only `servers:write`) and `XGPU_INFRA_WRITERS` (space-separated delegated actor IDs such as `user:1`). Without the writer list, delegated operation scopes alone govern writes. The overlay inherits the delegation key from the base Compose service.
3. Build the image, set `XGPU_INFRA_IMAGE_TAG` and `XGPU_INFRA_ENV_FILE` (absolute path) and append `compose.infra.yml` as a second Compose file. Recreate just `xgpu-plugin-infra`. The overlay uses `XGPU_CORE_URL=http://backend:9090`.
4. Register the service's GET /manifest via POST /plugins/register with base_url http://xgpu-plugin-infra:8000. Enable it if new. Core maps operations to MCP and renders the Infrastructure pages from the stored manifest. Re-register after upgrading it.

## Machine assignments

Sites are global. Use Project machines to create a project-owned host, or Machines for global inventory. Use a stable external UID. Import stores the host locally in Infra. It starts unassigned. Version 2 of the database schema preserves old Core links as Core assignments.

- Use Machines → Assign / release or call `infra.allocate_machine` with the external UID, the latest resource_version from `infra.list_machines`, and a consumer (core, harness, artex or unassigned). Only one consumer can hold a host. Allocation does not start agents.
- Sync Core publishes only Core assignments. Project-scoped requests use the project delegated by Core. A site sync may complete partially. Retry with the same UIDs. Agent enrollment is separate.
- A delegated `infra.inventory.read` from xgpu-harness or xgpu-artex returns only its project's assigned inventory. Pass the caller and project through Core. Payload fields cannot select a different consumer. Global inventory is for operators.
- Before a handoff, stop workloads and agents, then release with drained=true. This is an operator attestation. Infra also requires a published Core server to return a non-schedulable state after an offline observe-only update. If the first import timed out, retry sync to resolve the registration. The original Core ID remains for traceability. Returning a parked node to training requires an operator to re-enable scheduling in Core.
- Existing Core servers are not adopted. Removing an unassigned record leaves the actual host and any parked Core registration untouched.

Without a DSN the container uses SQLite at /data/infra.db. Changing stores does not migrate old records. Check and export any existing inventory first. Use an isolated database with TEST_INFRA_DSN to exercise the PostgreSQL tests.
