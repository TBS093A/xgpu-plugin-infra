"""What a template stack built: its outputs checked against the environment, then taken into the inventory.

After an apply the runner reports the stack's ``inventory`` and ``network`` outputs. They are checked
against the environment definition (roles, counts, one network for a cluster, the Kubespray preflight)
before any host is touched; the hosts then become managed machines of the project, allocated to the
environment's consumer, and the runner gets the Ansible inventory of the next stages.
"""

from __future__ import annotations

import ipaddress
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from xgpu_infra.domain import AllocationConflict, Consumer, ManagementMode
from xgpu_infra.kubespray import ClusterSpec, KubesprayHost, KubesprayLifecycleService
from xgpu_infra.service import InfraInventoryService


class Host(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,62}$")
    external_uid: str = Field(pattern=r"^[a-z0-9]+-[A-Za-z0-9-]{1,100}$")
    address: str
    private_address: str
    role: Literal["vps", "control_plane", "worker"]
    slot: int = Field(default=0, ge=0, le=5)
    sku: str = Field(min_length=1, max_length=160)

    @field_validator("address", "private_address")
    @classmethod
    def _ip(cls, value: str) -> str:
        return str(ipaddress.ip_address(value))


class Network(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    location: str
    domain: str = Field(min_length=1, max_length=200)
    jump_address: ipaddress.IPv4Address | None = None


class Outputs(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    inventory: tuple[Host, ...] = Field(default=(), max_length=200)
    network: Network

    def check(self, definition: dict[str, Any], *, destroyed: bool, maintenance: bool = False) -> None:
        """The stack built exactly the environment's pools, in its provider and location."""
        if (self.network.provider, self.network.location) != (definition["provider"], definition["location"]):
            raise ValueError("The stack ran in another provider or location than the environment")
        for field in ("name", "external_uid"):
            dupes = [v for v, n in Counter(getattr(h, field) for h in self.inventory).items() if n > 1]
            if dupes:
                raise ValueError(f"Duplicate host {field}: {', '.join(dupes)}")
        pools = pool_index(definition)
        built = Counter((h.role, h.slot) for h in self.inventory if not (maintenance and h.role == "worker"))
        wanted = Counter() if destroyed else Counter(
            {key: p["count"] for key, p in pools.items() if not (maintenance and key[0] == "worker")}
        )
        if built != wanted:
            raise ValueError(f"The stack built {dict(built)}, the environment defines {dict(wanted)}")
        wrong = [h.name for h in self.inventory if not (maintenance and h.role == "worker")
                 and h.sku != pools[h.role, h.slot]["type"]["sku"]]
        if wrong:
            raise ValueError(f"Hosts of another server type than their pool: {', '.join(wrong)}")


class EmptyStack(BaseModel):
    """Terraform removes both outputs after destroying the last resource."""

    inventory: tuple[()]
    network: dict = Field(max_length=0)


def checked_outputs(data, definition, *, destroyed, maintenance=False):
    if destroyed and data.get("network") == {}:
        return EmptyStack.model_validate(data)
    built = Outputs.model_validate(data)
    built.check(definition, destroyed=destroyed, maintenance=maintenance)
    return built


def site_of(definition: dict[str, Any]) -> str:
    return f"{definition['provider']}-{definition['location']}"


def pool_index(definition):
    return {(p["role"], p.get("slot", 0)): p for p in definition["pools"]}


def consumer(definition, pool):
    if pool["role"] == "control_plane" and definition.get("design"):
        return Consumer.FREE.value
    return pool.get("consumer") or definition.get("consumer") or Consumer.FREE.value


def enroll_agent(definition, pool):
    return consumer(definition, pool) == Consumer.CORE.value and (
        pool["role"] == "vps" or (pool["role"] == "worker" and bool(pool["type"].get("gpu_count")))
    )


def check_allocations(store, definition):
    """Do not change the destination of a leased worker on a plan or stale approval."""
    targets = {str(p.get("slot", 0)): consumer(definition, p)
               for p in definition["pools"] if p["role"] == "worker"}
    for m in store.list_machines(project_id=definition["project_id"]):
        if m.labels.get("xgpu-environment") != definition["name"] or m.labels.get("xgpu-role") != "worker":
            continue
        target = targets.get(m.labels.get("xgpu-pool", "0"))
        if m.consumer != Consumer.FREE and ((target and m.consumer.value != target)
                                          or (not target and m.consumer != Consumer.CORE)):
            raise ValueError(f"Drain and release {m.name} before changing its pool assignment")


def preflight(definition: dict[str, Any], outputs: Outputs, kubespray_version: str) -> dict[str, Any]:
    """The Kubespray rules (self-managed, a control plane, one network domain) on the hosts just built."""
    pools = pool_index(definition)
    spec = ClusterSpec(
        cluster_id=f"{definition['project_id']}/{definition['name']}",
        site=site_of(definition),
        project_id=definition["project_id"],
        provider_kind="self-managed",
        kubespray_version=kubespray_version,
        hosts=tuple(
            KubesprayHost(
                host_id=h.name,
                address=h.private_address,
                role=h.role,
                network_domain=outputs.network.domain,
                has_gpu=bool(pools[h.role, h.slot]["type"].get("gpu_count")),
            )
            for h in outputs.inventory
        ),
        etcd_backup_plan="kubespray etcd_backup_prefix on every control plane node",
    )
    return KubesprayLifecycleService().run_preflight(spec)


def ansible_inventory(definition: dict[str, Any], template_id: str, outputs: Outputs, *, cluster: bool) -> dict[str, Any]:
    """The YAML/JSON inventory of the bootstrap playbook and, for clusters, of Kubespray's groups."""
    hosts = {
        h.name: {
            "ansible_host": h.address,
            "ip": h.private_address,
            "access_ip": h.private_address,
            "xgpu_role": h.role,
            "xgpu_external_uid": h.external_uid,
        }
        for h in outputs.inventory
    }
    pools = pool_index(definition)
    for h in outputs.inventory:
        pool = pools.get((h.role, h.slot))
        if not pool:  # removed pool still present during pre-apply drain
            continue
        gpus = int(pool["type"].get("gpu_count") or 0)
        hosts[h.name].update(xgpu_pool=h.slot, xgpu_consumer=consumer(definition, pool),
                             xgpu_worker_gpus=gpus, xgpu_gpu_expected=gpus > 0,
                             xgpu_training=enroll_agent(definition, pool))
    variables: dict[str, Any] = {
        "xgpu_project_id": definition["project_id"],
        "xgpu_environment": definition["name"],
        "xgpu_template": template_id,
    }
    if outputs.network.jump_address:
        if outputs.network.provider != "aws" or (definition.get("design") or {}).get("mode") != "nat":
            raise ValueError("Unexpected bastion in inventory")
        variables["ansible_ssh_common_args"] = (
            '-o ProxyCommand="ssh -i /work/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes '
            '-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/work/known_hosts '
            f'-W %h:%p ubuntu@{outputs.network.jump_address}"'
        )
    elif (definition.get("design") or {}).get("mode") == "nat":
        raise ValueError("Missing AWS bastion")
    children: dict[str, Any] = {}
    if cluster:
        planes = {h.name: {} for h in outputs.inventory if h.role == "control_plane"}
        workers = {h.name: {} for h in outputs.inventory if h.role == "worker"}
        variables["supplementary_addresses_in_ssl_keys"] = [
            h.address for h in outputs.inventory if h.role == "control_plane"
        ]
        children = {
            "kube_control_plane": {"hosts": planes},
            "etcd": {"hosts": planes},
            "kube_node": {"hosts": workers or planes},
            "xgpu_agents": {"hosts": {n: {} for n in workers if hosts[n].get("xgpu_training")}},
            "xgpu_gpu": {"hosts": {n: {} for n in workers if hosts[n].get("xgpu_worker_gpus")}},
            "k8s_cluster": {"children": {"kube_control_plane": {}, "kube_node": {}}},
        }
    return {"all": {"vars": variables, "hosts": hosts, "children": children}}


def reconcile(svc: InfraInventoryService, definition: dict[str, Any], outputs: Outputs | EmptyStack) -> list[str]:
    """Record the built hosts as managed machines of the project and give the free ones to the
    environment's consumer; hosts of this environment the stack no longer has are retired or, when
    still allocated, marked offline. Returns what happened, one line per host, for the run's log."""
    pid, env, site = definition["project_id"], definition["name"], site_of(definition)
    pools = pool_index(definition)

    report: list[str] = []
    for host in outputs.inventory:
        pool = pools[host.role, host.slot]
        target = Consumer(consumer(definition, pool))
        existing = svc.store.get_machine(host.external_uid)
        if existing and host.role == "worker" and existing.consumer not in (Consumer.FREE, target):
            raise AllocationConflict("Release this worker before changing its destination")
        kind = pool["type"]
        machine, created = svc.import_host(
            external_uid=host.external_uid,
            name=host.name,
            site=site,
            owner_project_id=pid,
            management_mode=ManagementMode.MANAGED,
            online=True,
            address=host.address,
            gpu=[{"model": kind.get("gpu_model")}] * int(kind.get("gpu_count") or 0),
            cpu={"cores": kind["vcpus"]},
            ram=f"{kind['ram_mib']}MiB",
            labels={"xgpu-environment": env, "xgpu-role": host.role, "xgpu-sku": host.sku,
                    **({"xgpu-pool": str(host.slot)} if host.role == "worker" else {})},
        )
        line = f"{host.name}: {'recorded' if created else 'refreshed'}"
        if target != Consumer.FREE and machine.consumer == Consumer.FREE:
            svc.allocate(host.external_uid, target, revision=machine.resource_version, project_id=pid)
            line += f", allocated to {target.value}"
        report.append(line)
    kept = {h.external_uid for h in outputs.inventory}
    for machine in svc.store.list_machines(site=site, project_id=pid):
        if machine.labels.get("xgpu-environment") != env or machine.external_uid in kept:
            continue
        try:
            svc.destroy_machine(machine.external_uid, project_id=pid)
            report.append(f"{machine.name}: removed from the stack, forgotten")
        except (AllocationConflict, PermissionError, RuntimeError) as exc:
            svc.import_host(
                external_uid=machine.external_uid,
                name=machine.name,
                site=site,
                owner_project_id=pid,
                management_mode=machine.management_mode,
                online=False,
            )
            report.append(f"{machine.name}: removed from the stack, kept offline ({exc})")
    return report
