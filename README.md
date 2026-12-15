# xgpu-plugin-infra

Out-of-process infrastructure integration plugin for **XGPU** (ADR A01, A05, A07; Stage E2 `INF01`).

## Responsibilities & Boundaries

- Owns `Site` / `Location` and `Machine` inventory in its own durable plugin store (PostgreSQL or SQLite).
- Syncs discovered hosts into XGPU Core **exclusively** through the versioned Core API `POST /compute/v1/import-host` — never writes directly to Core PostgreSQL tables.
- Supports graduated `ManagementMode`:
  - `observe-only`: discovers & syncs host inventory/freshness without installing an agent, without taking ownership into Terraform, and strictly refuses `infra.destroy_machine` (`409 Conflict`).
  - `execution`: agent runs workloads while host lifecycle remains external.
  - `managed`: records management intent. The inventory operations do not provision, stop or decommission physical hosts.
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
- Without `XGPU_CORE_URL`, publishing (`infra.sync_inventory`, releasing or retiring a Core host,
  changing the mode of a published host) answers `503` instead of reporting hosts that never reached
  Core; recording a host with `infra.import_host` needs no Core; the in-memory fake Core is used only in the explicit
  insecure dev mode. `GET /health` reports which one is active as `core_sync`
  (`core-api` | `fake` | `disabled`).

## Quarantine scans

- `quarantine_dir` is resolved inside `XGPU_INFRA_QUARANTINE_ROOT` (relative to it, or absolute
  inside it; `..` and symlinks cannot leave it). Without the root, scans answer `503`.
- Symlinks are never followed (reported in `coverage.skipped_symlinks`), files above 5 MiB are
  reported unsupported, and more than 20 000 files make the scan `PARTIAL` — never `CLEAN`.

## Deployment with Core

1. Run `psql -f provision.sql` in the XGPU database once as its administrator, with a generated `INFRA_PASSWORD` environment variable. Infra connects as the new non-superuser role. It applies versioned DDL in `xgpu_infra/postgres.py` on startup, scoped to schema `xgpu_infra`.
2. Create a private env file outside the repository (mode 0600). Set `XGPU_INFRA_DSN=postgresql://xgpu_infra:<encoded-password>@postgres:5432/xgpu`, `XGPU_CORE_TOKEN` (Bearer credential with only `servers:write`) and `XGPU_INFRA_WRITERS` (space-separated delegated actor IDs such as `user:1`). Without the writer list, delegated operation scopes alone govern writes. The overlay inherits the delegation key from the base Compose service.
3. Build the image, set `XGPU_INFRA_IMAGE_TAG` and `XGPU_INFRA_ENV_FILE` (absolute path) and append `compose.infra.yml` as a second Compose file. Recreate just `xgpu-plugin-infra`. The overlay uses `XGPU_CORE_URL=http://backend:9090`.
4. Register the service's GET /manifest via POST /plugins/register with base_url http://xgpu-plugin-infra:8000. Enable it if new. Core maps operations to MCP and renders the Infrastructure pages from the stored manifest. Re-register after upgrading it.

- `XGPU_DELEGATION_SECRET`: the backend's delegation key (required).
- `XGPU_INFRA_DSN`: PostgreSQL for the inventory, catalogs, Terraform state and runs (schema
  `xgpu_infra`, versioned DDL, advisory locks). Without it, `XGPU_INFRA_DB` (default
  `/data/infra.db`, a volume) holds the inventory and catalogs in SQLite (WAL; the schema is
  versioned and migrated on start, and a database from a newer plugin version is refused). Unset,
  the inventory lives in memory and is lost on restart.
- `XGPU_CORE_URL` / `XGPU_CORE_TOKEN`: publish the inventory to the xgpu Core API (without them
  publishing is disabled, see above).
- `XGPU_INFRA_QUARANTINE_ROOT` (default `/data/quarantine`): the only directory scans may read.

## Machine assignments

Sites are global. Use Project machines to create a project-owned host, or Machines for global inventory. Use a stable external UID. Import stores the host locally in Infra. It starts unassigned. Version 2 of the database schema preserves old Core links as Core assignments.

- Use Machines → Assign / release or call `infra.allocate_machine` with the external UID, the latest resource_version from `infra.list_machines`, and a consumer (core, harness, artex or unassigned). Only one consumer can hold a host. Allocation does not start agents.
- Sync Core publishes only Core assignments. Project-scoped requests use the project delegated by Core. A site sync may complete partially. Retry with the same UIDs. Agent enrollment is separate.
- A delegated `infra.inventory.read` from xgpu-harness or xgpu-artex returns only its project's assigned inventory. Pass the caller and project through Core. Payload fields cannot select a different consumer. Global inventory is for operators.
- Releasing a Core host retires it through Core's `POST /compute/v1/retire-host`: Core drains its work first (`409` while attempts run: release again), then parks it with the agent token revoked. Hosts of other consumers need drained=true, an operator attestation that workloads and agents are stopped. If the first import timed out, retry sync to resolve the registration. The original Core ID remains for traceability. Returning a parked node to training requires an operator to re-enable scheduling in Core.
- Existing Core servers are not adopted. Removing an unassigned record leaves the actual host and any parked Core registration untouched.

Without a DSN the container uses SQLite at /data/infra.db. Changing stores does not migrate old records. Check and export any existing inventory first. Use an isolated database with TEST_INFRA_DSN to exercise the PostgreSQL tests.

## Project cloud catalog and definitions

Add `compose.catalog.yml` to the Compose files and set `XGPU_CLOUD_PROFILES_FILE` to an absolute private JSON file outside the checkout. The plugin runs as UID 10001 and needs read access to that mount. Keep credentials out of operation arguments, environment names, images and logs. Core records operation arguments. For deployments without Compose, mount the file read-only and set `XGPU_CLOUD_PROFILES` to its path inside the container.

The file is an array of profiles. Each profile is scoped to one Core project and a default region or zone. Optionally grant other regions using `allowed_locations`. Each extra region appears as `name@region` with its own cached offers. Use a new profile name for a different account. The sample below shows the shape only. Replace the placeholder through the deployment's secret management system.

```json
[
  {
    "project_id": 42,
    "name": "lab-fsn",
    "provider": "hetzner",
    "location": "fsn1",
    "allowed_locations": ["hel1"],
    "credentials": {"token": "<read-only token>"}
  }
]
```

| Provider | Location | Keys in credentials | Read API |
| --- | --- | --- | --- |
| hetzner | fsn1 | token | [Server Types](https://docs.hetzner.cloud/reference/cloud) |
| aws | eu-central-1 | access_key_id, secret_access_key, optional session_token | [DescribeInstanceTypes](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeInstanceTypes.html) |
| ovh | GRA11 | cloud_project and either token or client_id + client_secret | [EU Public Cloud flavors](https://developers.eu.ovhcloud.com/reference/public-cloud/compute/instances/service-references/) |
| azure | westeurope | subscription_id, tenant_id and either token or client_id + client_secret | [Resource SKUs](https://learn.microsoft.com/en-us/rest/api/compute/resource-skus/list) |
| gcp | europe-west4-a | cloud_project and either token or client_email + private_key | [Machine types](https://docs.cloud.google.com/compute/docs/reference/rest/v1/machineTypes/list) |

Use read-only provider grants. An operator must rotate supplied temporary tokens. OAuth credentials for Azure and OVH or a Google service account allow the adapter to acquire an access token during refresh. Profiles are read on demand. A replaced bind-mounted file can require recreating the plugin container.

1. Select the Core project in **Cloud catalog**. Use **Connect / refresh** on an authorized regional profile to test access and cache the returned catalog. **Clear catalog** deletes that snapshot and retains saved definitions. To revoke access, remove the grant from the secret file and rotate the provider credential. A failed or empty refresh preserves the previous snapshot. Check the refresh timestamp before planning. Large catalogs can exceed the Core transport timeout. Check the timestamp before retrying.
2. Select **Define environment** on a type. Enter a unique name, image, target consumer and node count. Kubespray definitions use this SKU for workers and a separate control-plane SKU with 1, 3 or 5 nodes. The image is a reference for later provisioning and is not validated against the cloud.
3. Review totals in **Environments**. Edits use optimistic revision checks. Definitions retain the selected machine specifications and a Terraform state key scoped to project and environment. No CLI, cloud provisioning, billing queries, agent deployment or cluster operations run here.

For MCP, provide the Core project in `params.project_id`. Read operations are `infra.list_profiles`, `infra.list_server_types` (optional profile and search), `infra.list_environments` and `infra.estimate_costs`. Writes are `infra.refresh_catalog`, `infra.disconnect_profile` and `infra.save_environment`. They require project write access, the appropriate plugin scope and any configured operator allowlist. Group membership is not inferred from a project ID.

A listed type does not guarantee capacity. Restriction, regional activation and stock signals differ across providers. Unknown fields remain unset. Disk sizes describe the provider's included or instance storage, and GPU counts describe attached accelerators where reported. No separate disks, optional accelerators, or rates are inferred.

### Cost estimates

Hetzner profiles read the account currency from /pricing and regional net prices from /server_types. Both endpoints must be accessible. The estimates cover compute only. Monthly and hourly rates are alternative scenarios. Saved definitions retain prices as of catalog_at until explicitly updated. Project totals separate currencies and put missing monthly prices in an Unpriced row. AWS, Azure and OVH use operator-imported price snapshots on the next catalog refresh. GCP exposes sizing only. No provider invoice or usage records are fetched.

## Cloud settings

Use HTTPS or a localhost tunnel. Add compose.vault.yml and set XGPU_VAULT_KEY_FILE to the absolute path of a protected random 32-byte binary key readable by UID 10001. Back it up separately from the database before storing real credentials. Changing this key without re-encrypting existing records makes them unreadable. On all replicas use the same persistent key. Browser challenges live in one process for 120 seconds and require sticky routing or one worker.

Select a project in Cloud settings. Use a unique lowercase profile name, a region (zone on GCP) and revision 0. For rotation provide the current revision and all replacement fields. Credentials must permit regional catalog reads. Verification runs before persistence. Refresh Cloud catalog after saving. Clearing a cached catalog leaves credentials intact. Revoke compromised credentials at the provider. File-based profiles remain operator-managed.

The browser encrypts form fields before submitting to Tower. Never paste secrets into a generic operation, MCP call, project label, or CLI argument. The plugin binds encrypted records to project, name and revision. Restrict permission to install plugins, manage credentials and access the running container. The plugin can decrypt stored credentials. The key must stay outside the database.

## Public prices

Run from the Compose directory. Each command replaces a single snapshot after a complete fetch. With compose.refresh.yml enabled, imported markets are checked automatically. Existing project definitions keep their prices until saved again.

```sh
docker compose exec -T xgpu-plugin-infra python -m xgpu_infra.rates aws eu-central-1
docker compose exec -T xgpu-plugin-infra python -m xgpu_infra.rates azure westeurope
docker compose exec -T xgpu-plugin-infra python -m xgpu_infra.rates ovh PL
```

Search in Public prices or infra.public_offers using provider, market, search and offset. AWS uses shared Linux On-Demand EC2, Azure uses standard consumption without Windows, Spot or Low Priority. OVH uses the explicitly selected subsidiary and optional product suffix, for example PL:3AZ. For file profiles specify ovh_markets as a map from region to billing market. No automatic market inference. Public monthly figures use 730 hours. Conflicting rates are omitted. Provider availability, actual invoices, credits, taxes and optional services require separate checks.

### Freshness and capacity

Add compose.refresh.yml to COMPOSE_FILE for XGPU_CLOUD_AUTO_REFRESH=1. The plugin checks due work once per minute. Connected catalogs (after the first Connect / refresh) update every five minutes. Clearing the catalog unsubscribes that profile. Imported public markets and supported markets linked to active catalogs refresh hourly. AWS uses a conditional request with the previous ETag. Overlapping refresh loops use PostgreSQL advisory locks. Failed reads leave the previous snapshot in place. A snapshot older than two intervals is marked stale. Visible comparison tables reload every five minutes. Manual refresh also works.

Project environments preserve their original totals alongside a current monthly estimate when every pool has a recent rate. Rate changes never edit approved definitions. No currency conversion. Price order is within currency. The hourly budget requires a currency. Public sizing filters include known hardware only. EC2 public GPU counts are limited to G, Gr and P families because the pricing CSV also counts some non-GPU accelerators.

Use infra.compare_offers, infra.provider_regions and infra.account_limits with a Core project. Regions and quotas use a connected profile name and query the provider on request. Additional permissions may be needed for AWS DescribeRegions and ListServiceQuotas, Azure subscription locations and Compute usages, OVH regions and quotas, or GCP zones and regions. AWS reports applied EC2 limits without usage. Hetzner quotas require its console. GCP usage is regional. Discovery does not grant access or reserve stock. Only an explicit positive Hetzner location availability flag passes the confirmed stock filter.

## Dashboard

Edit the [plugin-owned UI sources](ui/README.md) and regenerate the installation manifest with `python ui/build.py`. The public comparison view and cloud connection controls use isolated frames. The remaining widgets use the declarative renderer.

## Terraform HTTP state (PostgreSQL and private S3)

Add compose.terraform.yml to Compose. Set XGPU_TF_CONFIG_FILE to a protected absolute JSON file readable by container UID 10001. Without this overlay the HTTP routes stay disabled. The JSON fields are endpoint, bucket, access, secret, key and signing. Generate key and signing independently with openssl rand -hex 32. Use a dedicated bucket and credentials limited to s3:GetObject and s3:PutObject on its objects. Back up the encryption key separately together with synchronized database and object backups. Replacing the key without re-encryption makes old versions unreadable. Keep the service on a trusted private network. Use TLS for any traffic crossing hosts.

Save an environment in Infra first. For a trusted operator on the Compose host, run the following in a fresh directory with an empty HTTP backend block. Disable shell tracing. The generated file contains a one-hour credential for a single project/environment/stack. Pass it only to an isolated runner on the plugin network. Never commit it, put credentials in HCL or forward state to Core. Use a new credential for each run.

~~~sh
umask 077
docker compose exec -T xgpu-plugin-infra python -m xgpu_infra.tfhttp issue 42 dev network > runner.env
~~~

~~~hcl
terraform {
  backend "http" {}
}
~~~

Pass runner.env via Docker --env-file, delete it after use and run terraform init followed by plan in the container. Terraform supplies the lock UUID. Disabling locking prevents writes. State v4 up to 16 MiB is accepted. A PostgreSQL transaction serializes publication, and each AES-GCM object has a unique path and conditional create. A failed transaction can leave an unreferenced encrypted object. Preserve these objects for reconciliation. The local simulation in terraform.py is independent of this backend.

Infra → Terraform state shows project stacks and the 100 latest revisions through the existing cloud read scope. No raw state, credentials or recovery actions are available there. For recovery, stop runners and reconcile actual resources and any emergency local state first. Use the same operator command prefix as above with these arguments.

- inspect 42 dev network shows the current serial and active fence.
- release 42 dev network --expected 8 --source 12 closes only expired fence 12 at serial 8. Use -1 for an empty stack.
- restore 42 dev network --expected 8 --source 4 publishes version 4 as serial 9 on an unlocked stack. This does not roll back cloud resources. Review a fresh plan before applying.

Run pytest with TEST_INFRA_DSN and TEST_TF_CONFIG pointing at disposable PostgreSQL and S3 configuration for the integration test. It retains test data.

## Provisioning runner

The runner builds an environment's stack from one of two sources and then configures its hosts.

**Templates** (default): the stacks, the Ansible bootstrap and the Kubespray settings live in this
repository under [`templates/`](templates/README.md) and ship in both images. Choose New plan in
Infra → Terraform with an environment and, optionally, a template (empty: the only template that fits
the environment's provider and kind). The run pins the digest of the whole template bundle, the
cloud profile revision and, for clusters, the Kubespray release; the runner refuses a job pinned to
another bundle, and a change of any of them makes a queued run stale. Each environment gets its own
ed25519 SSH key, made by the plugin on first use and stored encrypted with the state key: the public
half goes to Terraform (`TF_VAR_ssh_public_key`), the private half only to approved applies and
`configure` runs.

After an approved template apply the runner reports the stack's `inventory` and `network` outputs.
The plugin checks them against the environment (roles, counts, server types, provider and location,
the Kubespray preflight for clusters), records the hosts as managed machines of the project, gives
free ones to the environment's consumer (Core training, Harness or Artex), retires hosts the stack no
longer has, and answers with the stages to run: the Ansible bootstrap (`templates/ansible`), then
Kubespray at the pinned release (cloned into a virtualenv of the job) for clusters. The run ends
CONFIGURED, or CONFIGURE_FAILED with the infrastructure in place; Configure hosts (`intent:
configure`) runs the stages again without touching Terraform resources. The Kubespray release is set
per project in Infra → Cloud settings (`infra.save_runner_settings`), beside the credentials.

Every command's output is redacted (cloud credentials, tokens, keys) and streamed to the plugin: Run
log (`infra.tf_run_log`) follows it live, and each post is the run's heartbeat (a run silent for 25
minutes times out).

### Git sources

Build Dockerfile.runner with docker build -f Dockerfile.runner -t xgpu-infra-runner:local . and set XGPU_TF_RUNNER_IMAGE to this tag. Add compose.runner.yml after compose.terraform.yml. The optional worker uses an isolated Compose network and tmpfs. Set XGPU_TF_WORKER_FILE to a file containing openssl rand -hex 32 output and, for Git sources, XGPU_TF_SOURCES_FILE to a protected JSON array (templates need none). Both must be readable by group 10001, mode 0640, owned by a different user from the job UID 20002. Never commit these files. Recreate services when replacing file mounts.

~~~json
[{"project_id":42,"environment":"dev","stack":"main","repo":"https://github.com/example/infrastructure.git","branch":"main","directory":"infra/dev"}]
~~~

Each entry grants execution to exactly that repo, branch, directory and stack. Use a protected branch with trusted contributors and reviewed modules pinned to immutable revisions. Terraform providers and provisioners execute code with network access and can use environment credentials even during planning. This worker is suitable for trusted code only. An optional token field supplies a read-only GitHub token during fetch. To expose Hetzner or AWS credentials to a job, explicitly add cloud (matching the environment profile name) and credential_revision (matching a saved vault revision). Otherwise no cloud credentials are injected. The worker passes the environment definition as TF_VAR_xgpu_environment. Use an empty HTTP backend block, commit the provider lockfile and avoid symlinks or checked-in state.

In Infra → Terraform choose New plan. Select plan, destroy or drift. Refresh to see the last 100 runs, their stage logs, commit, resource actions and plan digest. Raw provider logs and values are excluded. Drift runs use refresh-only and cannot be approved. Only REVIEW plans can execute, once, within 30 minutes. Use Approve and execute after reviewing the intent and changes. A new plan supersedes pending review. Apply fetches the original SHA and verifies the stored binary plan digest. The runner uses UID 20002 and Linux Landlock for Git, Terraform, Ansible and Kubespray and exits after each job. Linux Landlock support is required. Terraform commands time out after 30 minutes, Ansible after an hour, Kubespray after three.

If apply fails or its result is lost, UNCERTAIN blocks the stack. Stop the worker, inspect actual resources, state and locks. When Terraform emitted errored.tfstate and the plugin received it, the encrypted rescue copy can be exported using docker compose exec -T xgpu-plugin-infra python -m xgpu_infra.reconcile export RUN_UUID with stdout redirected into a protected file. A container crash or API outage can prevent rescue. Reconcile manually before using the same command with acknowledge in place of export. Acknowledgment only unblocks the queue. It never writes state or releases locks.

## Code layout

- `handlers.py`: every manifest operation and capability as a typed handler (Pydantic input, use
  case, access policy: any / project / signed project / global). The service refuses to start when
  the manifest and this registry disagree.
- `app.py`: the HTTP adapter (delegation token, project and consumer-plugin scoping, the optional
  writer allowlist, domain errors -> HTTP); `tfhttp.py` / `runs.py` add the Terraform state backend
  and the runner API; `worker.py` is the runner itself (self-contained, its own image).
- `templates/` + `templates.py`: the provisioning templates and their catalog; `provisioned.py`: a
  template stack's outputs checked and taken into the inventory; `runner_settings.py`: the
  per-project Kubespray release.
- `service.py` / `domain.py`: the inventory use cases and model; `ports.py`: the Core API port and
  adapters; `store.py` / `postgres.py`: the stores; `environments.py`, `catalog.py`, `rates.py`,
  `comparison.py`, `vault.py`: project cloud catalogs, prices and credentials.
- `ui/`: the plugin-owned pages compiled into the manifest by `python ui/build.py`.
- CI validates `plugin.manifest.json` with Core's own contract code from `xgpu-backend` `develop`
  (`tests/test_manifest_contract.py`; locally: `XGPU_CORE_SRC=<xgpu-backend>/application_v2`).

## Infrastructure workspace (1.14)

Use the dashboard host with hierarchical frame support. The four pages replace the old form menu. Select a project before editing. All visible projects runs a separate authorized read per project and disallows writes. A failed read is marked as a partial result. Manage hierarchy opens the Core organization dashboard.

- Overview shows topology from template groups and inventory. Host configuration and drift checks reuse the bound source. Removal always starts with a plan. Successful template configuration publishes Core compute nodes from that run only, excluding control-plane nodes. Harness and Artex see their allocations through the inventory capability.
- Create uses built-in templates or the approved Git source list. The Code tab shows template files or the approved Git source descriptor. The wizard uses vault profiles, catalog prices and the selected project. AWS Ubuntu choices use regional public SSM parameters when permitted. A saved environment and its initial plan are committed together. Read the plan before approving. Logs are redacted and polled while active.
- Billing separates monthly estimates from imported totals. For AWS and Azure, enable project and environment tags named xgpu-project and xgpu-environment. Grant ce:GetCostAndUsage or Azure Cost Management query access respectively. Refresh for a selected month and environment. UnblendedCost and PreTaxCost cover tagged usage only. Zero cost may indicate missing tags. For all providers you can import normalized CSV with header environment,provider,month,amount,currency and rows such as lab,hetzner,2026-12,31.25,EUR. Each upload replaces matching monthly totals for the selected project. For bulk automation pipe the same CSV with an additional project_id column to python -m xgpu_infra.charges inside the plugin container.
- Settings loads stable Kubespray releases from GitHub with a 15 minute cache and bundled fallback. Selecting a release does not upgrade existing clusters. Saved credentials remain sealed by the dashboard and are never passed to the frame.

Migration 10 adds cloud_charges to the plugin schema. Back up the schema before deployment. Earlier images refuse a newer schema.

### Training VPS enrollment

Template VPS environments allocated to Core can be planned locally. Before approval, the Infra
operator must allow the routed HTTPS API base in `XGPU_AGENT_TOWER_URLS` (comma-separated, Infra
service in compose.runner.yml). Optionally allow OTLP HTTP gateways in `XGPU_AGENT_OTLP_URLS`.
Choose the exact approved URLs in project Settings and generate a new plan. Empty lists disable
delivery. The VPS checks Tower connectivity during bootstrap, after Terraform creates the host.
A valid URL alone cannot guarantee network connectivity or prevent charges after approval.

The runner builds the agent from templates/agent.commit for amd64 and arm64. Bootstrap installs
Docker and prepares NVIDIA hosts (automatic driver installation on Ubuntu only). Enrollment uses
the existing Core import API. The runner stages credentials on tmpfs and installs a root-only
environment file. Infra retains an encrypted retry copy until registration is confirmed and
allows retries for 24 hours. Use Configure to retry. If the first import response was lost or
the retry window expired and the host has no credentials, recover the token in Tower. Existing
agents reuse their credentials. This flow excludes repository stacks and Kubernetes.

### Kubespray GPU workers and maintenance

Core template clusters with GPU workers use the same project Tower settings as VPS agents.
On the Infra service set `XGPU_K8S_WORKLOAD_IMAGE` to an operator-approved, pullable image
(`registry/path@sha256:<64 lowercase hex characters>`) with the native training tools required
by the jobs. Plan again after changing the image. Only run trusted workloads in this mode.
The agent runs as UID 10001 in the same pod as its native tasks. Each worker reserves all
its advertised GPUs. The control plane receives no agent credentials.

Bootstrap installs drivers and Toolkit on GPU workers. After Kubespray the runner configures
containerd, the xgpu-nvidia RuntimeClass and NVIDIA device plugin for the labeled nodes.
Use dedicated clusters without an existing GPU operator or conflicting device plugin.
Infra checks allocatable GPUs before requesting tokens. In xgpu-system each node gets its
own Secret and node-specific DaemonSet with a read-only mount of the pinned agent binary.
Restrict namespace access and enable encryption of Secrets at rest. Remove orphaned Secrets
and DaemonSets when retiring individual workers. A local etcd backup also contains Secrets.

From Overview, Cluster health checks the API, node readiness and etcd. Back up etcd also saves
and validates a snapshot under /var/backups/xgpu-etcd on the first control-plane host.
Copy backups off-node and manage retention separately. Reconcile cluster reruns bootstrap and
Kubespray cluster.yml and can disrupt workloads. Schedule it during a maintenance window.

### Node operations and resizing

Select a worker on the project diagram to inspect its node and pods, cordon, uncordon or
drain it. Scheduling controls apply to Kubernetes only. Drain respects PodDisruptionBudgets
and local data. DaemonSets remain running. For a managed GPU worker, stop training before
using Stop agent on the cordoned node. This deletes just its node-specific DaemonSet and
keeps the Secret for reconciliation. The aggregate scope is read-only.

Scale workers writes the revised desired count and generates a Terraform plan for review.
Existing template stacks on AWS and Hetzner use indexed workers. Before applying a reduction,
cordon and drain the highest indices and stop their agents. The runner validates the prior
inventory and planned removals, checks remaining pods, and snapshots etcd before apply.
It refuses replacements and control-plane deletions during normal resizing. After a successful
reduction it removes the retired Kubernetes Nodes and per-worker agent Secrets. A failed
post-apply cleanup requires checking the cluster before retrying. Full environment destruction
uses the separate destruction flow.

Upgrade uses the Kubespray release selected for the project. During a maintenance window,
stop training and review release compatibility before confirming. The runner reads the default
Kubernetes version from the checked-out release, rejects downgrades and skipped minors, checks
cluster health, saves a local etcd snapshot, runs upgrade-cluster.yml with serial=1 and checks
API and kubelet versions afterward. There is no automatic rollback.

### Visual Designer

Open Designer on a project environment or continue from Instances in the creation wizard.
The canvas is constrained to the four bundled templates. Drag cards to save their layout with
the environment. Select a network or pool to change the actual Terraform inputs. The pool uses
the connected profile catalog. Each stack has one compute SKU and Kubernetes adds a separate
control-plane SKU. Git sources retain their own network and module contracts.

Preview HCL displays the same designer.auto.tfvars generated for the runner, plus the bundled
Terraform sources. The file contains no SSH private key or provider credentials. Network layout
coordinates remain in the plugin database. Save & plan persists a new revision, including the
layout, and requests a plan. Apply requires a separate approval. Inspect replacement actions
carefully, especially for existing machines when changing subnets.

AWS supports public nodes or a private node subnet with a separate public subnet for a NAT
gateway and SSH bastion. The bastion uses the selected Ubuntu AMI and t3.micro or t4g.micro.
Set the SSH source to the runner's actual IPv4 egress CIDR for NAT. Ansible connects through
the bastion. NAT, public IPv4, storage, traffic and bastion charges are outside the compute
estimate. A NAT gateway provides no inbound route to a local Tower.

Hetzner adds an optional private LAN to public VPS hosts. Kubernetes requires the LAN.
Public templates retain the existing default public SSH and Kubernetes API rules when the
source CIDR is empty. Set the source explicitly to restrict them.

### Mixed Kubernetes worker pools

Designer supports one main pool and up to five additional pools within the 200-node
inventory limit. Each pool selects a catalog SKU, quantity and destination. The project
workspace offers Training plus enabled Harness and Artex integrations. Overview can scale
a single pool and review lists monthly compute estimates per pool. Plan and approve as usual.

The main pool keeps the existing worker[count] addresses. Extra nodes use extra_worker
with stable slot/index keys. Hetzner reserves 200 addresses per slot starting at offset
256 + slot * 200. If needed, enlarge the subnet before deployment. For reductions, remove
only drained workers in the plan. Avoid mixing a reduction with other pool additions or
SKU changes. The runner refuses replacements during a resize.

Kubernetes nodes expose xgpu.io/pool (pool-0 through pool-5), xgpu.io/consumer (core,
harness or artex) and xgpu.io/accelerator (nvidia or cpu). Use the consumer selector in
the corresponding workload plugin. These labels support scheduling and do not enforce
tenant isolation. Only Core GPU workers get Tower agent DaemonSets. Harness and Artex own
their runtimes. Stop workloads and agents before using Release assignment on the selected
worker. Release every assigned worker in a pool before changing its destination.

### Project drafts and workload registry

Select a project in Infra Overview and choose **Open Designer**. A draft stores the
layout, node counts, consumers and software choices in Infra PostgreSQL. There is
one draft per project and bundled template. Saving checks the previous revision
and rejects stale writes. It requires no cloud credentials and starts no Terraform run.
Connect a provider and select instance types before planning.

`infra.list_workloads` returns the project catalog and drafts. Harness and Artex can
publish immutable versioned metadata with `infra.publish_workload` using signed
project delegation, their own namespace and cloud write permission. Published
metadata cannot execute code. Only bundled roles can be scheduled by the runner.
Disabling the collector skips installation and does not uninstall an existing one.

### Resource dependencies

Open **Dependencies** in Designer to inspect prerequisites and dependents.
The logical graph covers bundled AWS and Hetzner designs. It is not a Terraform
state inventory or a prediction of provider changes. Drafts omit GPU-dependent
software until sizing. Connected previews and new design runs use the same
graph builder and resolved workload versions. Graph schema 1 represents edges
from prerequisite to dependent. Canvas coordinates do not affect the graph.

### GitOps and CI reports

**GitOps & CI** previews the bundled HCL, provider locks, shared modules and
three GitHub Actions workflows. Examples are read-only. For a saved Designer
environment the plugin recomputes the reviewed digest before opening a draft
PR. It creates a feature branch in an existing initialized repository. It
does not merge, publish cloud credentials, apply changes or migrate state.
Review existing files under the generated paths in the PR before merging.

Provision an operator-owned /data/gitops.json in the plugin container, mode
0600, as an array of bindings. Supply a distinct random webhook secret for
each repository. Prefer a read-only secret mount. The following is a schema
example with placeholders, not a credential.

    [{"repo":"org/team-infra","repo_id":123,"scope":"group","projects":[7,9],
      "branch":"main","secret":"<random webhook secret, at least 32 characters>"}]

Use scope project with a single ID for a dedicated repository. Each project
belongs to at most one binding. Group membership is an explicit operator
allowlist, not synchronized from Tower. Shared Git readers can read the entire
repository. Use different repos for different trust boundaries. Paths are
projects/<id>/environments/<name> and workflow names start with
xgpu-p<id>-<environment>-. Pre-merge validates with the backend disabled,
post-merge records the revision, and matching xgpu-p<id>-<environment>-v*
tags generate a checksum summary. No CI job gets cloud credentials.

For in-app publication and manual sync, provision a repository-limited token
as the optional token field via the protected mount. Enable Actions read and
Contents, Workflows and Pull requests write. No token is needed for reports
delivered to POST /hooks/github. Subscribe to workflow_run as application/json
using the binding secret. The plugin checks the raw body signature and the
repository ID and name. The latest status is stored per project, repository,
run and attempt. A stale delivery cannot reopen a finished attempt.

On local Docker hosts without inbound HTTPS, use the host GitHub CLI account
with bash ci-relay.sh org/team-infra (or append --once). INFRA_CONTAINER
overrides the Compose container name. The relay polls the last 100 runs every
120 seconds, sends only run metadata through docker exec and signs callbacks
inside the plugin container. It does not forward the CLI token. Use a host
service manager for startup after reboot. Reports are informational and grant
no deployment approval.

### Pipeline registry

In GitOps & CI, select a release and review the generated files. The project
default starts at Terraform validation 1.0.0. Release 1.1.0 also checks the
environment directory with the pinned Trivy container and embedded checks.
Report mode shows high and critical findings in the Actions log. The other
modes fail the job for critical findings or for both high and critical ones.
Workflow success in report mode does not imply a clean scan.

Pre-merge always runs on matching pull requests. In 1.1.0 the post-merge
and release triggers can each switch from automatic to workflow_dispatch.
The workflow must exist on the default branch for manual dispatch.
The operator still manages required checks in GitHub branch protection.

Save project defaults persists a versioned selection in Infra PostgreSQL
using optimistic concurrency. Changing the defaults never rewrites a repo.
Preview and publish accept the same optional JSON-encoded pipeline selection.
The digest binds the generated files including the triggers and scan policy.
Publications still require a saved environment and a configured binding.

### Group credentials and repository evidence

Install group-access.sql once as the database owner on a shared PostgreSQL
deployment. It exposes project/group membership, group ownership and admin IDs
to the plugin via read-only views. The plugin does not get direct table grants.
Without this adapter project credentials still work. Group writes require a
signed user delegation and group or platform administrator privileges.
Select a project in the target group, then use the sealed group form over
HTTPS or localhost. A local profile with the same name takes precedence.
Recheck and refresh the catalog after a credential change. Removing a
project from a group takes effect on its next credential lookup.

Deploy ci_evidence.py beside ci-relay.sh. The local relay examines the 20 most
recent runs for stack directories at their exact commit and Trivy IDs and
severities. It forwards no raw logs. Missing evidence is unknown. A PR
snapshot does not imply a deployed environment. GitOps shows up to five
recent plan previews per mapped environment and the saved compute estimate,
not a provider invoice or a predicted cost delta.

### Regional connections

The project and group forms discover provider locations when saving keys.
Use different connection names for different accounts. The project profile
takes precedence over an inherited profile of the same name. The API still
accepts an explicit location for older clients. Replacing a restricted
connection through the UI discovers all accessible locations.

In Settings, Sync all locations subscribes the selected connection in this
project. Hetzner returns all locations in a single paginated catalog. Other
providers use the background refresher (XGPU_CLOUD_AUTO_REFRESH=1). Catalogs
and prices may take several cycles. Quotas reads provider data for the
selected location, subject to API support and permissions.

For a new bundled environment use Find a placement to compare the main pool
across connections of that template's provider. Offers are per node, ranked
by monthly net price within each currency. Only current, priced entries
without a known restriction qualify. Listings do not guarantee stock or
quota. Choose an offer to select its regional profile and SKU, then review
the remaining node pools. A Terraform environment still uses one location.

## Optional Hetzner snapshots

Overview → Snapshots is available for a single training VPS managed by the
bundled Hetzner template on the main stack. Drain work before shutdown.
The regular removal action creates no snapshot. For a checkpoint, review the
destroy plan and approve it once. The runner checks the actual server ID in
the plan, refuses attached volumes, requests graceful shutdown and waits for
a fresh image. It records the image against the leased run before invoking
Terraform. On checkpoint failure it attempts to restart a previously running
server. Check Hetzner for billable orphan images if a request times out.

The price comes from the connection's Hetzner pricing API. The history shows
creation-time compressed sizes at today's rate. This is not a provider invoice.
External deletion does not remove a history entry. Retained images contain
sensitive data. Restrict access to the cloud account and delete old copies
there. The snapshot action never deletes past images.

Restore after a successful destroy using the same project, environment,
revision and connection. Full setup reruns configuration. Skip bootstrap
requires the same template bundle. Both wait for SSH and enroll the new host
with fresh credentials. An image is used at creation only. Changing the
image field on a running VPS does not replace its root disk.

## Cross-provider migration

Overview → Migrate opens a separate target in the same project. Pick a
connection, location, image and compatible instance types in the wizard.
Review the target network and SSH source before submitting. The planner
checks the pool roles, sizes, CPU, RAM, GPU counts and workload assignments.
Only bundled targets (AWS and Hetzner) are supported. Data transfer is
limited to one directly reachable VPS on each side.

* Infrastructure builds a fresh environment. It never needs a source SSH key.
* Medium stages executable files and shared libraries from standard system
  paths and /opt. It does not infer a complete application dependency graph.
* Deep stages the root filesystem with numeric owners, ACLs and extended
  attributes. Separate volumes, virtual filesystems, the previous transfer
  directory and agent enrollment secrets are excluded. Freeze application
  writes first. A running filesystem is not a database-consistent backup.

For data transfer an operator must allow the exact project, source name,
target name and mode via XGPU_MIGRATION_TRANSFERS on the plugin service
(for example 1/train-a/train-b/medium). Separate grants with commas.
Revoke after use. Missing authorization blocks planning. The plugin checks
the last configured source and its revision again at claim time.

Both transfer modes can expose sensitive files to administrators of the
target cloud. SSH streams the archive via the runner. The target checks
the archive and stores it in /var/lib/xgpu-migration/<run UUID>/payload.tar.
Use a target disk large enough for both the OS and archive. Failed transfers
can leave payload.part on that machine. Application restore, secrets rotation,
DNS cutover and source deletion require separate operator decisions. Never
overwrite live boot files or restore old node identities. Neither transfer
mode skips the target OS bootstrap.
