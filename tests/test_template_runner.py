"""The plugin's provisioning templates and what happens to a template stack's outputs."""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from xgpu_infra import provisioned, runs, templates, worker
from xgpu_infra.domain import Consumer, ManagementMode
from xgpu_infra.ports import FakeCoreInventoryAdapter, SqliteInventoryStore
from xgpu_infra.service import InfraInventoryService

CLUSTER = {
    "name": "dev",
    "project_id": 7,
    "provider": "hetzner",
    "location": "fsn1",
    "kind": "kubespray",
    "image": "ubuntu-24.04",
    "profile": "main",
    "consumer": "core",
    "pools": [
        {"role": "control_plane", "count": 1, "type": {"sku": "cx32", "vcpus": 4, "ram_mib": 8192}},
        {
            "role": "worker",
            "count": 2,
            "type": {"sku": "gx11", "vcpus": 8, "ram_mib": 32768, "gpu_count": 1, "gpu_model": "RTX 4000"},
        },
    ],
}


def _host(name, uid, role, sku, ip):
    return {
        "name": name,
        "external_uid": uid,
        "address": f"203.0.113.{ip}",
        "private_address": f"10.42.0.{ip}",
        "role": role,
        "sku": sku,
    }


def _outputs(*hosts, domain="hetzner/fsn1/network-1"):
    return {
        "inventory": list(hosts),
        "network": {"provider": "hetzner", "location": "fsn1", "domain": domain},
    }


BUILT = _outputs(
    _host("xgpu-7-dev-cp-0", "hcloud-1", "control_plane", "cx32", 10),
    _host("xgpu-7-dev-w-0", "hcloud-2", "worker", "gx11", 11),
    _host("xgpu-7-dev-w-1", "hcloud-3", "worker", "gx11", 12),
)


# --- catalog -------------------------------------------------------------------------------------


def test_catalog_ships_a_complete_stack_per_provider_and_kind():
    catalog = templates.catalog()
    assert {(t.provider, t.kind) for t in catalog.values()} == {
        ("hetzner", "vps"),
        ("hetzner", "kubespray"),
        ("aws", "vps"),
        ("aws", "kubespray"),
    }
    for template in catalog.values():
        stack = templates.ROOT / "terraform" / template.id
        for name in ("versions.tf", "variables.tf", "main.tf", "outputs.tf", ".terraform.lock.hcl"):
            assert (stack / name).is_file(), f"{template.id}/{name}"
        assert 'backend "http" {}' in (stack / "versions.tf").read_text()
        assert 'output "inventory"' in (stack / "outputs.tf").read_text()
        roles = {g.get("role") for g in template.topology["groups"]} - {None}
        assert roles == ({"control_plane", "worker"} if template.kind == "kubespray" else {"vps"})


def test_environment_gets_its_only_fitting_template_and_image_is_checked():
    assert templates.for_environment(CLUSTER).id == "hetzner-kubespray"
    assert templates.for_environment({**CLUSTER, "kind": "vps"}, "hetzner-vps").id == "hetzner-vps"
    with pytest.raises(ValueError, match="builds kubespray on aws"):
        templates.for_environment(CLUSTER, "aws-kubespray")
    with pytest.raises(ValueError, match="AMI"):
        templates.for_environment({**CLUSTER, "provider": "aws", "image": "ubuntu-24.04"})


def test_template_files_are_served_for_the_code_preview():
    described = templates.describe(templates.get("aws-vps"), files=True)
    assert described["digest"] == templates.bundle_digest()
    assert "main.tf" in described["files"] and "template.json" in described["files"]
    assert "lock" not in " ".join(described["files"])


def test_bundle_digest_covers_paths_and_contents(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "main.tf").write_text("x")
    first = worker.tree_digest(tmp_path)
    (tmp_path / "a" / ".terraform").mkdir()
    (tmp_path / "a" / ".terraform" / "cache").write_text("ignored")
    assert worker.tree_digest(tmp_path) == first
    (tmp_path / "a" / "main.tf").write_text("y")
    assert worker.tree_digest(tmp_path) != first
    (tmp_path / "a" / "main.tf").write_text("x")
    (tmp_path / "a" / "main.tf").rename(tmp_path / "a" / "other.tf")
    assert worker.tree_digest(tmp_path) != first


def test_kubespray_versions_default_is_tested():
    known = templates.kubespray_versions()
    assert known["default"] in known["tested"]
    assert known["repository"].startswith("https://github.com/kubernetes-sigs/kubespray")


# --- run requests --------------------------------------------------------------------------------


def _row(**kw):
    return {"project_id": 7, "environment": "dev", "stack": "main", "intent": "plan", "template": "", **kw}


def test_template_runs_are_validated_without_a_git_source():
    runs.validate(_row())
    runs.validate(_row(template="hetzner-kubespray", intent="configure"))
    with pytest.raises(HTTPException):
        runs.validate(_row(template="nope"))
    with pytest.raises(HTTPException):
        runs.validate(_row(intent="apply"))
    git = {**_row(template=None), "repo": "https://example.test/a.git", "branch": "main", "directory": "."}
    runs.validate(git)
    with pytest.raises(HTTPException):
        runs.validate({**git, "intent": "configure"})  # Git stacks have no host stages


def test_runner_log_redacts_secrets_and_their_base64():
    redact = worker.redactor(["hcloud-secret-token", "short", ""])
    assert redact("token hcloud-secret-token used") == "token [REDACTED] used"
    assert redact("short stays") == "short stays"
    assert runs._LOG_SECRETS.sub(lambda m: (m.group(1) or "") + "[REDACTED]", "password=hunter22 ok") == (
        "password=[REDACTED] ok"
    )


def test_runner_reads_the_inventory_contract_from_terraform_outputs():
    outputs = {"inventory": {"value": BUILT["inventory"]}, "network": {"value": BUILT["network"]}, "x": {}}
    assert worker.inventory_contract(outputs) == BUILT


# --- outputs -------------------------------------------------------------------------------------


def test_outputs_must_build_exactly_the_environment():
    provisioned.Outputs.model_validate(BUILT).check(CLUSTER, destroyed=False)
    with pytest.raises(ValueError, match="built"):
        provisioned.Outputs.model_validate(_outputs(*BUILT["inventory"][:2])).check(CLUSTER, destroyed=False)
    with pytest.raises(ValueError, match="another provider"):
        provisioned.Outputs.model_validate({**BUILT, "network": {**BUILT["network"], "location": "nbg1"}}).check(
            CLUSTER, destroyed=False
        )
    wrong_sku = _outputs(*BUILT["inventory"][:2], {**BUILT["inventory"][2], "sku": "cx32"})
    with pytest.raises(ValueError, match="server type"):
        provisioned.Outputs.model_validate(wrong_sku).check(CLUSTER, destroyed=False)
    twice = _outputs(*BUILT["inventory"][:2], {**BUILT["inventory"][2], "external_uid": "hcloud-2"})
    with pytest.raises(ValueError, match="Duplicate"):
        provisioned.Outputs.model_validate(twice).check(CLUSTER, destroyed=False)
    with pytest.raises(ValueError):
        provisioned.Outputs.model_validate(_outputs({**BUILT["inventory"][0], "address": "not-an-ip"}))
    provisioned.Outputs.model_validate(_outputs()).check(CLUSTER, destroyed=True)


def test_kubespray_preflight_runs_on_the_built_hosts():
    built = provisioned.Outputs.model_validate(BUILT)
    assert provisioned.preflight(CLUSTER, built, "v2.27.0")["host_count"] == 3


def test_ansible_inventory_has_kubespray_groups_for_clusters_only():
    built = provisioned.Outputs.model_validate(BUILT)
    inventory = provisioned.ansible_inventory(CLUSTER, "hetzner-kubespray", built, cluster=True)["all"]
    assert inventory["hosts"]["xgpu-7-dev-w-0"]["ansible_host"] == "203.0.113.11"
    assert inventory["hosts"]["xgpu-7-dev-w-0"]["ip"] == "10.42.0.11"
    assert list(inventory["children"]["kube_control_plane"]["hosts"]) == ["xgpu-7-dev-cp-0"]
    assert inventory["children"]["etcd"] == inventory["children"]["kube_control_plane"]
    assert len(inventory["children"]["kube_node"]["hosts"]) == 2
    assert inventory["vars"]["supplementary_addresses_in_ssl_keys"] == ["203.0.113.10"]
    flat = provisioned.ansible_inventory(CLUSTER, "hetzner-vps", built, cluster=False)["all"]
    assert flat["children"] == {} and "supplementary_addresses_in_ssl_keys" not in flat["vars"]


def test_built_hosts_become_managed_machines_of_the_environment_consumer():
    svc = InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=FakeCoreInventoryAdapter())
    report = provisioned.reconcile(svc, CLUSTER, provisioned.Outputs.model_validate(BUILT))
    assert report[0] == "xgpu-7-dev-cp-0: recorded, allocated to core"
    machines = {m["external_uid"]: m for m in svc.list_machines(project_id=7)}
    assert set(machines) == {"hcloud-1", "hcloud-2", "hcloud-3"}
    worker_host = machines["hcloud-2"]
    assert worker_host["consumer"] == Consumer.CORE.value
    assert worker_host["management_mode"] == ManagementMode.MANAGED.value
    assert worker_host["site"] == "hetzner-fsn1"
    assert worker_host["gpu"] == [{"model": "RTX 4000"}]
    assert worker_host["labels"]["xgpu-environment"] == "dev"

    # a second apply that keeps the hosts changes no allocation
    again = provisioned.reconcile(svc, CLUSTER, provisioned.Outputs.model_validate(BUILT))
    assert again[0] == "xgpu-7-dev-cp-0: refreshed"

    # a host the stack no longer has (never published to Core) is retired and forgotten
    fewer = {**CLUSTER, "pools": [CLUSTER["pools"][0], {**CLUSTER["pools"][1], "count": 1}]}
    report = provisioned.reconcile(svc, fewer, provisioned.Outputs.model_validate(_outputs(*BUILT["inventory"][:2])))
    assert report[-1] == "xgpu-7-dev-w-1: removed from the stack, forgotten"
    assert {m["external_uid"] for m in svc.list_machines(project_id=7)} == {"hcloud-1", "hcloud-2"}


def test_unassigned_environment_hosts_are_recorded_but_not_allocated():
    svc = InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=FakeCoreInventoryAdapter())
    provisioned.reconcile(svc, {**CLUSTER, "consumer": "unassigned"}, provisioned.Outputs.model_validate(BUILT))
    assert {m["consumer"] for m in svc.list_machines(project_id=7)} == {"unassigned"}


def test_bundled_templates_match_the_json_contract():
    for manifest in (templates.ROOT / "terraform").glob("*/template.json"):
        assert json.loads(manifest.read_text())["id"] == manifest.parent.name


def test_empty_terraform_outputs_retire_hosts_only_on_destroy():
    svc = InfraInventoryService(store=SqliteInventoryStore(":memory:"), core=FakeCoreInventoryAdapter())
    provisioned.reconcile(svc, CLUSTER, provisioned.Outputs.model_validate(BUILT))
    empty = worker.inventory_contract({})
    with pytest.raises(ValueError):
        provisioned.checked_outputs(empty, CLUSTER, destroyed=False)
    with pytest.raises(ValueError):
        provisioned.checked_outputs({**empty, "inventory": BUILT["inventory"]}, CLUSTER, destroyed=True)
    built = provisioned.checked_outputs(empty, CLUSTER, destroyed=True)
    provisioned.reconcile(svc, CLUSTER, built)
    assert not svc.list_machines(project_id=7)


def test_bootstrap_disk_check_applies_to_hetzner_root_disks_only():
    small = {"type": {"sku": "cpx02", "disk_gb": 20}}
    with pytest.raises(ValueError, match="cpx02.*30 GiB"):
        templates.validate_bootstrap({**CLUSTER, "pools": [*CLUSTER["pools"], small]})
    assert not templates.disk_issue("hetzner", 40)
    assert not templates.disk_issue("aws", 20)
