"""Versioned, deterministic GitHub Actions bundles for Infra."""

import hashlib
import json
import re

from xgpu_infra import designer, templates
from xgpu_infra.pipeline_registry import STAGES, Selection, scan

TF = "hashicorp/terraform@sha256:6bbb82d575aa7bd4f0a2c6e3a0838ab9590426c08a71d7a2783643f01004d356"
CHECKOUT = "actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09"
ENV = r"[a-z][a-z0-9-]{0,47}"


def workflow(key, stage, branch, directory, stack, selection):
    path = f".github/workflows/{key}-{stage}.yml"
    filters = f"""branches: ['{branch}']
    paths: ['{directory}/**', '{path}']"""
    if stage == "release":
        filters = f"tags: ['{key}-v*']"
    trigger = (
        "workflow_dispatch:"
        if selection.manual(stage)
        else f"{STAGES[stage]}:\n    {filters}"
    )
    extra = ""
    if stage == "post-merge":
        extra = """
      - name: Record reviewed revision
        run: git rev-parse HEAD >> "$GITHUB_STEP_SUMMARY"
"""
    if stage == "release":
        extra = f"""
      - name: Record release checksums
        run: git ls-files -z -- {directory} | xargs -0 sha256sum >> "$GITHUB_STEP_SUMMARY"
"""
    return (
        path,
        f"""# XGPU Infra pipeline {selection.version}
name: {key}-{stage}
'on':
  {trigger}
permissions:
  contents: read
concurrency:
  group: {key}-{stage}-${{{{ github.ref }}}}
  cancel-in-progress: {str(stage == "pre-merge").lower()}
jobs:
  quality-gate:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: {CHECKOUT}
        with:
          persist-credentials: false
      - name: Check committed files
        run: |
          if git ls-files -- '{directory}' | grep -Eq '(^|/)(\\.terraform/|[^/]*\\.tfstate($|\\.)|[^/]*\\.tfplan$|[^/]*\\.pem$)'; then
            echo "State, plans, credentials and Terraform caches must stay outside Git."
            exit 1
          fi
      - name: Terraform checks
        run: |
          set -eu
          tf() {{
            docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/{directory}:/src" -w /src/{stack} {TF} "$@"
          }}
          tf fmt -check -recursive /src
          tf init -backend=false -input=false -lockfile=readonly
          tf validate -no-color
{scan(selection, directory)}{extra}""",
    )


DEFAULT_SELECTION = Selection()


def bundle(pid, template, branch, definition=None, *, selection=DEFAULT_SELECTION):
    env = definition["name"] if definition else "example"
    if not re.fullmatch(ENV, env) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_./-]{0,99}", branch
    ):
        raise ValueError("Invalid environment or target branch")
    key = f"xgpu-p{pid}-{env}"
    directory = f"projects/{pid}/environments/{env}"
    root = templates.ROOT / "terraform"
    files = {}
    folders = [template.id]
    if template.provider == "aws":
        folders.append("modules/aws-network")
    for folder in folders:
        for path in sorted((root / folder).iterdir()):
            if path.suffix == ".tf" or path.name == ".terraform.lock.hcl":
                files[f"{directory}/{folder}/{path.name}"] = path.read_text(
                    encoding="utf-8"
                )
    if definition:
        if definition["project_id"] != pid:
            raise ValueError("Wrong project")
        files[f"{directory}/{template.id}/designer.auto.tfvars"] = designer.render(
            definition
        )
    files[f"{directory}/.gitignore"] = (
        ".terraform/\n*.tfstate*\n*.tfplan\n*.pem\n*.tfvars\n!designer.auto.tfvars\n"
    )
    files.update(
        workflow(key, stage, branch, directory, template.id, selection)
        for stage in STAGES
    )
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return {
        "files": files,
        "digest": digest,
        "root": directory,
        "version": selection.version,
        "example": not definition,
    }
