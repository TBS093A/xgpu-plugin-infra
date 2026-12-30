# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- **release:** keep ghcr.io login active for SLSA OCI provenance attestation (#73)

### Security
- **security:** add SECURITY.md, CODEOWNERS, Dependabot, and SLSA/Cosign release attestations (#60)

## [v0.14.1] - 2026-12-30

### Other
- **license:** relicense to GNU AGPL-3.0 (#59)

## [v0.14.0] - 2026-12-30

### Added
- **finops:** add infra.finops_report consumer attribution (core/harness/artex), idle waste & telemetry coverage (#58)

## [v0.13.0] - 2026-12-17

### Added
- **infra:** highlight partial Terraform components and review guarded removal plans (#56)

## [v0.12.3] - 2026-12-17

### Other
- Merge pull request #53 from TBS093A/chore/ai-workflow
- Merge branch 'develop' into chore/ai-workflow
- **ci:** take the gate scripts from TBS093A/xgpu-ci (d0849f63) (#54)
- **ai:** let the reviewer navigate with rag-local
- run the PostgreSQL store tests, coverage floor; CLAUDE.md and reviewer

## [v0.12.2] - 2026-12-15

### Fixed
- **infra:** check live Hetzner capacity before creating planned servers

### Other
- Merge pull request #55 from TBS093A/fix/hetzner-placement-preflight
- Merge branch 'develop' into fix/hetzner-placement-preflight

## [v0.12.1] - 2026-12-15

### Fixed
- **infra:** require Core sync before applying agent plans and explain enrollment failures

### Other
- Merge pull request #52 from TBS093A/fix/infra-enrollment-preflight

## [v0.12.0] - 2026-12-15

### Added
- **infra:** show Terraform deployment and drift for each environment stack

### Other
- Merge pull request #51 from TBS093A/feat/infra-overview-state
- Refresh signed frame digest and normalize status model literals

## [v0.11.0] - 2026-12-15

### Added
- **infra:** gate Hetzner VPS removal on verified snapshot and support restore

### Other
- Merge pull request #49 from TBS093A/feat/infra-hetzner-snapshots
- Merge remote-tracking branch 'origin/develop' into feat/infra-hetzner-snapshots
- **infra:** verify health version against the shipped manifest

## [v0.10.1] - 2026-12-15

### Fixed
- **infra:** handle empty destroy outputs and reject undersized Hetzner root disks

### Other
- Merge pull request #48 from TBS093A/feat/infra-smoke-lifecycle
- **ui:** refresh workspace integrity digest

## [v0.10.0] - 2026-12-15

### Added
- **infra:** sync cloud connections and compare regional placements across accounts
- **infra:** discover cloud locations when saving group and project credentials
- **infra:** inherit encrypted group profiles and surface GitOps evidence
- **infra:** version pipeline templates and save project CI controls
- **infra:** publish project GitOps bundles and report signed GitHub workflow runs
- **infra:** trace logical dependencies from draft to pinned template run
- **infra:** expose project design drafts and versioned workload registry
- **infra:** provision and assign independent Kubernetes worker pools
- **infra:** design networks and compute pools with Terraform input preview
- **infra:** operate Kubernetes nodes, resize workers and upgrade from the project map
- **infra:** enroll GPU workers in pods and expose Kubespray health and etcd backups
- **infra:** bootstrap and enroll training VPS agents through Ansible
- **infra:** retrieve Azure charges and regional AWS Ubuntu images
- **infra:** project workspace, provisioning wizard, charge reports and release picker

### Other
- Merge pull request #47 from TBS093A/feat/infra-connection-pool
- **infra:** invoke group challenge with operation payload
- **ui:** include GitOps in navigation and frame contract checks

## [v0.9.0] - 2026-12-14

### Added
- **runner:** provisioning templates in the plugin, host stages (Ansible, Kubespray), live run log

### Fixed
- **runner:** page leads within Core's 200 characters, documented open egress of AWS nodes

### Other
- Merge pull request #34 from TBS093A/feat/template-runner

## [v0.8.0] - 2026-12-14

### Added
- **infra:** execute reviewed Git Terraform plans in a disposable runner
- **infra:** encrypted Terraform HTTP state with fenced project locks and recovery
- **infra:** project catalog controls with host-confirmed frame actions
- **infra:** ship UI sources and a pinned standalone price comparison view
- **infra:** refresh provider offers and compare regional prices, GPU availability and quotas
- **infra:** encrypted project cloud credentials and public compute prices
- **infra:** connect regional project catalogs and estimate Hetzner compute costs
- **infra:** collect application logs, metrics and OTLP spans with private Compose services
- **infra:** add five regional cloud catalogs and project environment definitions
- **infra:** isolate project machine assignments and gate Core publication
- **infra:** own PostgreSQL inventory, expose site tools and sync hosts through Core

### Other
- Merge pull request #33 from TBS093A/feat/integrate-provisioning-chain
- integrate the provisioning chain (#18-#27) with the handler registry and Core retirement
- reconcile project catalog with deployed Infra observability

## [v0.7.1] - 2026-12-14

### Changed
- **infra:** handler registry, versioned thread-safe store, manifest contract checked by Core

### Other
- Merge pull request #31 from TBS093A/refactor/handler-registry-store-contract

## [v0.7.0] - 2026-12-14

### Added
- **infra:** destroy retires the host in Core; explicit management-mode change; ops declared sync

### Other
- Merge pull request #30 from TBS093A/feat/retire-and-mode-change

## [v0.6.2] - 2026-12-14

### Other
- Merge pull request #29 from TBS093A/docs/core-token-infra-import
- the Core token needs servers:write and infra:import

## [v0.6.1] - 2026-12-14

### Fixed
- **security:** project isolation from the delegation token, confined quarantine scans, no silent fake Core

### Other
- Merge pull request #28 from TBS093A/fix/p0-tenant-isolation-quarantine-core-sync
- rename the test delegation key so gitleaks does not flag it

## [v0.6.0] - 2026-12-11

### Added
- **ui:** dashboard section in purple

### Other
- Merge pull request #17 from TBS093A/feat/dashboard-section

## [v0.5.0] - 2026-12-11

### Added
- **image:** container image, built and smoke-tested in pre-merge, published on release

### Other
- Merge pull request #16 from TBS093A/feat/container-image

## [v0.4.2] - 2026-12-11

### Fixed
- **security:** fail closed without XGPU_DELEGATION_SECRET; insecure dev mode only explicitly

### Other
- Merge pull request #15 from TBS093A/fix/delegation-fail-closed
- sort imports in the fail-closed delegation test

## [v0.4.1] - 2026-12-11

### Fixed
- **security:** defer default app startup check to ASGI lifespan so explicit secret injection works (#14)

## [v0.4.0] - 2026-12-11

### Added
- **security:** require XGPU_DELEGATION_SECRET at startup in production (#13)

## [v0.3.1] - 2026-12-11

### Other
- **pre-merge:** upload merged gate-results.json artifact for async agent callbacks (#12)

## [v0.3.0] - 2026-12-11

### Added
- **observability:** configure otlphttp/gateway exporter with JSON encoding for XGPU Core OTLP ingest (#11)

## [v0.2.0] - 2026-12-11

### Added
- **authz:** enforce receiver-side Core delegation token verification on operations & capabilities

### Other
- Merge pull request #10 from TBS093A/feat/delegation-token-verification

## [v0.1.1] - 2026-12-11

### Other
- Merge pull request #9 from TBS093A/chore/rename-to-xgpu-plugin-infra
- align workflows and docs with TBS093A/xgpu-plugin-infra
