"""The provisioning templates shipped with the plugin (``templates/`` of this repository).

The catalog is read from the directory the images carry; a run pins ``bundle_digest()``, the digest
of the whole directory, and the runner refuses to execute a different copy. Each stack's
``template.json`` says which environments it fits (cloud provider and kind), how to reach its hosts
and which stages follow Terraform.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from xgpu_infra.worker import tree_digest

ROOT = Path(os.getenv("XGPU_INFRA_TEMPLATES") or Path(__file__).resolve().parent.parent / "templates")
_PREVIEW_LIMIT = 64 * 1024


class Template(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,47}$")
    name: str
    description: str
    provider: Literal["hetzner", "aws"]
    kind: Literal["vps", "kubespray"]
    ssh_user: str = Field(pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    image_pattern: str
    image_hint: str
    stages: tuple[Literal["ansible", "kubespray"], ...]
    topology: dict[str, Any]

    @model_validator(mode="after")
    def _stages_fit_the_kind(self) -> Template:
        if (self.kind == "kubespray") != ("kubespray" in self.stages):
            raise ValueError(f"Template {self.id}: Kubespray clusters, and only they, run the kubespray stage")
        re.compile(self.image_pattern)
        return self

    def check_image(self, image: str) -> None:
        if not re.fullmatch(self.image_pattern, image):
            raise ValueError(f"Template {self.id} needs {self.image_hint}, not {image!r}")


@lru_cache(maxsize=1)
def catalog() -> dict[str, Template]:
    """Every stack under ``templates/terraform`` (``modules`` holds shared modules, not stacks)."""
    found: dict[str, Template] = {}
    for manifest in sorted((ROOT / "terraform").glob("*/template.json")):
        template = Template.model_validate(json.loads(manifest.read_text(encoding="utf-8")))
        if template.id != manifest.parent.name:
            raise ValueError(f"{manifest}: id {template.id!r} differs from its directory")
        found[template.id] = template
    return found


@lru_cache(maxsize=1)
def bundle_digest() -> str:
    return tree_digest(ROOT)


def get(template_id: str) -> Template:
    template = catalog().get(template_id)
    if template is None:
        raise ValueError(f"Unknown template {template_id!r}")
    return template


@lru_cache(maxsize=1)
def minimum_free_disk():
    defaults = (ROOT / "ansible/roles/linux/defaults/main.yml").read_text(encoding="utf-8")
    match = re.search(r"^xgpu_min_disk_gb:[ \t]*(\d+)[ \t]*$", defaults, re.MULTILINE)
    if not match:
        raise ValueError("Missing Linux bootstrap disk requirement")
    return int(match[1])


def disk_issue(provider, disk_gb):
    # Only Hetzner reports the root disk here. AWS reports instance storage.
    if provider == "hetzner" and disk_gb is not None and disk_gb <= minimum_free_disk():
        return f"Ansible needs {minimum_free_disk()} GiB free after installing the OS"
    return ""


def validate_bootstrap(definition):
    for pool in definition["pools"]:
        node = pool["type"]
        issue = disk_issue(definition["provider"], node.get("disk_gb"))
        if issue:
            raise ValueError(f"{node['sku']}: {issue}")


def for_environment(definition: dict[str, Any], template_id: str | None = None) -> Template:
    """The template a run of this environment uses: the requested one, checked to fit, or the only fit."""
    fits = [t for t in catalog().values() if (t.provider, t.kind) == (definition["provider"], definition["kind"])]
    if template_id:
        template = get(template_id)
        if template not in fits:
            raise ValueError(
                f"Template {template_id} builds {template.kind} on {template.provider}; this environment is "
                f"{definition['kind']} on {definition['provider']}"
            )
    elif len(fits) == 1:
        template = fits[0]
    else:
        raise ValueError(f"No single template for {definition['kind']} on {definition['provider']}: choose one")
    template.check_image(definition["image"])
    return template


def kubespray_versions() -> dict[str, Any]:
    return json.loads((ROOT / "kubespray" / "versions.json").read_text(encoding="utf-8"))


def describe(template: Template, *, files: bool = False) -> dict[str, Any]:
    """The catalog entry for the views; with ``files`` also the stack's source, for the code preview."""
    out = {**template.model_dump(mode="json"), "digest": bundle_digest()}
    if files:
        stack = ROOT / "terraform" / template.id
        out["files"] = {
            path.name: path.read_text(encoding="utf-8")[:_PREVIEW_LIMIT]
            for path in sorted(stack.iterdir())
            if path.is_file() and path.suffix in (".tf", ".json")
        }
        if template.provider == "aws":
            for path in sorted((stack.parent / "modules" / "aws-network").glob("*.tf")):
                out["files"]["../modules/aws-network/" + path.name] = path.read_text(encoding="utf-8")[:_PREVIEW_LIMIT]
    return out
