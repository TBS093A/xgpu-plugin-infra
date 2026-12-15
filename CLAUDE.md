# xgpu-plugin-infra

An out-of-process infrastructure plugin of the xgpu platform (Core is `TBS093A/xgpu-backend`). It
owns sites, the machine inventory, project cloud catalogs, Terraform state and runs, and the
provisioning runner. It publishes hosts to Core only through the Core API. The README describes
each feature; its "Code layout" section maps them to files.

## Rules

1. **Fail closed.** The plugin starts only with `XGPU_DELEGATION_SECRET`. Every operation checks the
   delegation token, its project and its scopes. A token pinned to a project scopes every read and
   write to that project, whatever the input says. `XGPU_PLUGIN_INSECURE_DEV_MODE` is for local
   development only. Never add a path that skips these checks.
2. **Core only through its API.** Use `POST /compute/v1/import-host` and `retire-host` through the
   Core port in `ports.py`. Never write to Core tables. Without `XGPU_CORE_URL`, publishing answers
   `503`; it never fakes success. The in-memory fake Core is only for the explicit dev mode.
3. **One registry of operations.** Every manifest operation and capability is a typed handler in
   `handlers.py` (Pydantic input, use case, access policy). `app.py` only authenticates, resolves
   the handler and maps domain errors to HTTP, and it knows no operation by name. The service
   refuses to start when the manifest and the registry disagree. UI pages are built into the
   manifest by `python ui/build.py`, so never edit the `ui` block by hand.
4. **Own storage, versioned.** Data lives in the plugin's own store: PostgreSQL schema
   `xgpu_infra` (`postgres.py`) or SQLite (`store.py`). Schema changes are new numbered DDL steps
   in both stores, never edits to old steps. A database from a newer version is refused.
5. **Secrets.** Cloud credentials, Terraform state and runner env are encrypted or kept out of
   responses, logs and operation output (Core keeps that output in its history). Agent tokens never
   pass through this plugin.
6. **Destructive actions are explicit.** Retiring, releasing or resizing a host drains its work
   first (`409` while attempts run) or requires an operator attestation. Nothing tears down a real
   host implicitly.
7. **Tests with every change**, on both stores (the `store_factory` fixture runs each case on SQLite
   and PostgreSQL).

## Commands

```bash
pip install -r requirements.txt pytest pytest-cov ruff
pytest tests                                    # SQLite only; [postgres] cases skip
# both stores, as CI runs it (the schema is what provision.sql creates in production)
docker run -d --name infra-test-pg -p 127.0.0.1:55434:5432 \
  -e POSTGRES_USER=xgpu -e POSTGRES_PASSWORD=xgpu -e POSTGRES_DB=infra_test postgres:16
docker exec infra-test-pg psql -U xgpu -d infra_test -c "CREATE SCHEMA xgpu_infra"
TEST_INFRA_DSN=postgresql://xgpu:xgpu@127.0.0.1:55434/infra_test pytest --cov=xgpu_infra tests
ruff check xgpu_infra tests
XGPU_CORE_SRC=../xgpu-backend/application_v2 pytest tests/test_manifest_contract.py
python ui/build.py                              # after changing ui/
```

## Workflow

- `ci-gate.py`, `build-pr-comment.py` and `ci-shared.py` come from
  [TBS093A/xgpu-ci](https://github.com/TBS093A/xgpu-ci), pinned in `.github/ci-shared.lock`.
  Never edit them here: the `shared-ci` check fails on that. Change them in xgpu-ci, then run
  `python3 ci-shared.py update <commit>`. This repository's rows of the PR comment table are in
  `.github/ci-gates.json`.
- Branch from `develop` (`feat/…`, `fix/…`, `chore/…`). PRs target `develop`, and commits follow
  Conventional Commits with a scope.
- `pre-merge` is the gate. It runs gitleaks, Trivy (fs, config), ruff, pytest on SQLite and
  PostgreSQL with a coverage floor, the manifest contract against Core `develop`, and an image
  build with a smoke test.
- A change to an operation's input, scopes or output shape is a contract change: bump the manifest
  version (minor for additions, major for breaking changes). Core's CI validates the manifest of the **latest
  release** (`plugin-manifests` job in xgpu-backend).
- The PR description says what changed and why it was done this way. `/review` runs the
  `reviewer` subagent on the diff.
