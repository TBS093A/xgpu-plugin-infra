# xgpu-plugin-infra

Out-of-process infrastructure integration plugin for **XGPU** (ADR A01, A05, A07; Stage E2 `INF01`).

## Responsibilities & Boundaries

- Owns `Site` / `Location` and `Machine` inventory in its own durable plugin store (`SqliteInventoryStore` by default for local-lab).
- Does **not** provision infrastructure. The provisioning prototypes (Terraform runner, Ansible
  bootstrap, cloud/multicloud adapters, fleet autoscaler, Kubespray, Kubernetes connector) were
  never reachable from the service and were removed; they are in the history up to `v0.7.1`.
- Syncs discovered hosts into XGPU Core **exclusively** through the versioned Core API `POST /compute/v1/import-host` — never writes directly to Core PostgreSQL tables.
- Supports graduated `ManagementMode`:
  - `observe-only`: discovers & syncs host inventory/freshness without installing an agent, without taking ownership into Terraform, and strictly refuses `infra.destroy_machine` (`409 Conflict`).
  - `execution`: agent runs workloads while host lifecycle remains external.
  - `managed`: full infrastructure lifecycle managed by `xgpu-infra`.
- `infra.change_management_mode` moves a machine between modes through Core (core API ≥ 2.2.0):
  promotion out of `observe-only` keeps the host **cordoned** until the agent runs — issue its token
  in XGPU (`POST /servers/{id}/token`), install the agent, uncordon; the token never travels through
  this plugin, whose operation output is kept in Core's history. Demotion to `observe-only` revokes
  the agent token and is refused while work runs on the host.
- `infra.destroy_machine` **retires** the machine through Core's `POST /compute/v1/retire-host`:
  Core drains the host's work first (the operation answers `409` while attempts run — run it again),
  then parks the host (MAINTENANCE, OFFLINE, agent token revoked) and the plugin forgets it. The host
  itself is not torn down: there is no provisioner in production.
- Every operation runs synchronously within its declared deadline (`mode: sync`).
- Exposes PLG01-compliant `plugin.manifest.json`, `GET /health`, `GET /manifest`, `POST /operations/execute`, and `POST /capabilities/{name}`.

## Delegation (fail-closed)

- `XGPU_DELEGATION_SECRET` is **required**: the plugin refuses to start without it. It must equal `XGPU_DELEGATION_SECRET` of XGPU Core (a key used only for delegation, never Core's `SECRET_KEY`).
- `XGPU_PLUGIN_INSECURE_DEV_MODE=true` skips token verification for local development only; it is ignored when `XGPU_ENV=production`.
- Project isolation follows the token: a token pinned to a project scopes every read and write to that
  project (list, sync, import, destroy), whether or not the input repeats `project_id`. A machine of
  another project is "not found" for destroy and a `409` for re-import.

## Core sync (never a silent fake)

- `XGPU_CORE_URL` + `XGPU_CORE_TOKEN` (both required together): imports and syncs go to Core's
  `POST /compute/v1/import-host`. The token is a project service-account token holding
  `servers:write` **and** `infra:import`, and the plugin must be installed and enabled in Core:
  Core accepts `external_plugin_id: xgpu-infra` only from such a credential, and a re-import only
  refreshes hosts of the token's own project.
- Without `XGPU_CORE_URL`, `infra.import_host` / `infra.sync_inventory` answer `503` instead of
  reporting hosts that never reached Core; the in-memory fake Core is used only in the explicit
  insecure dev mode. `GET /health` reports which one is active as `core_sync`
  (`core-api` | `fake` | `disabled`).

## Quarantine scans

- `quarantine_dir` is resolved inside `XGPU_INFRA_QUARANTINE_ROOT` (relative to it, or absolute
  inside it; `..` and symlinks cannot leave it). Without the root, scans answer `503`.
- Symlinks are never followed (reported in `coverage.skipped_symlinks`), files above 5 MiB are
  reported unsupported, and more than 20 000 files make the scan `PARTIAL` — never `CLEAN`.

## Running as a container

Every release publishes `ghcr.io/tbs093a/xgpu-plugin-infra:<version>` (and `:latest`). The service
listens on port 8000. Environment:

- `XGPU_DELEGATION_SECRET`: the backend's delegation key (required).
- `XGPU_INFRA_DB` (default `/data/infra.db`, a volume): the inventory database (SQLite, WAL; the
  schema is versioned and migrated on start, and a database from a newer plugin version is refused).
  Unset, the inventory lives in memory and is lost on restart.
- `XGPU_CORE_URL` / `XGPU_CORE_TOKEN`: push the inventory to the xgpu Core API (without them host
  import and sync are disabled, see above).
- `XGPU_INFRA_QUARANTINE_ROOT` (default `/data/quarantine`): the only directory scans may read.

```bash
docker run -d -p 8000:8000 -e XGPU_DELEGATION_SECRET=... ghcr.io/tbs093a/xgpu-plugin-infra:latest
```

Then install it in xgpu: Plugins -> Available on GitHub -> Install, with the service URL the
backend reaches (in docker compose: `http://xgpu-plugin-infra:8000`).

## Code layout

- `handlers.py`: every manifest operation and capability as a typed handler (Pydantic input +
  use case). The service refuses to start when the manifest and this registry disagree.
- `app.py`: the HTTP adapter (delegation token, project scoping, domain errors -> HTTP).
- `service.py` / `domain.py`: the inventory use cases and model; `ports.py`: the Core API port and
  adapters; `store.py`: the inventory store.
- CI validates `plugin.manifest.json` with Core's own contract code from `xgpu-backend` `develop`
  (`tests/test_manifest_contract.py`; locally: `XGPU_CORE_SRC=<xgpu-backend>/application_v2`).
