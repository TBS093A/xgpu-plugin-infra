"""Validated network and layout for the bundled stacks. No user-supplied HCL."""

import json
from ipaddress import IPv4Network
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Coord = Annotated[int, Field(ge=0, le=1000)]
Node = Literal[
    "network",
    "edge",
    "subnet",
    "control_plane",
    "worker",
    "vps",
    "pool1",
    "pool2",
    "pool3",
    "pool4",
    "pool5",
]
PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


class Design(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cidr: str
    subnet: str
    mode: Literal["public", "nat", "private_lan"]
    skip_collector: list[Literal[0, 1, 2, 3, 4, 5]] = Field(default_factory=list, max_length=6)
    edge: str = ""
    ssh: str = ""
    layout: dict[Node, Annotated[list[Coord], Field(min_length=2, max_length=2)]] = (
        Field(default_factory=dict)
    )

    def check(self, provider, kind, count, planes):  # noqa: C901
        if provider not in ("aws", "hetzner") or count + planes > 200:
            raise ValueError("Select an AWS or Hetzner stack with up to 200 nodes")
        if self.ssh and ("/" not in self.ssh or IPv4Network(self.ssh).prefixlen == 0):
            raise ValueError(
                "Use the runner's IPv4 network, for example 203.0.113.1/32"
            )
        if self.mode == "public" and provider == "hetzner":
            if kind != "vps":
                raise ValueError("Hetzner clusters require a private LAN")
            return
        if self.mode == "private_lan" and provider != "hetzner":
            raise ValueError("Select public or NAT routing for AWS")
        network, subnet = IPv4Network(self.cidr), IPv4Network(self.subnet)
        if (
            not any(network.subnet_of(block) for block in PRIVATE)
            or not 16 <= network.prefixlen <= 27
        ):
            raise ValueError("Use a private IPv4 network between /16 and /27")
        if not subnet.subnet_of(network) or subnet.prefixlen > 28:
            raise ValueError(
                "Nodes must use a subnet within the network, /28 or larger"
            )
        needed = (
            count + planes + 5 if provider == "aws" else count + (257 if planes else 11)
        )
        if subnet.num_addresses < needed:
            raise ValueError(
                "Subnet is too small for the selected nodes and reserved addresses"
            )
        if self.mode == "nat":
            if provider != "aws" or not self.ssh:
                raise ValueError(
                    "AWS NAT requires a restricted SSH source for the bastion"
                )
            edge = IPv4Network(self.edge)
            if (
                not edge.subnet_of(network)
                or edge.overlaps(subnet)
                or edge.prefixlen > 28
            ):
                raise ValueError(
                    "Choose a separate public subnet inside the VPC, /28 or larger"
                )


def check_worker_subnet(design, pools):
    # Keep IPs stable when a lower-numbered pool is scaled or removed.
    if (
        max(256 + item.slot * 200 + item.count for item in pools)
        >= IPv4Network(design.subnet).num_addresses
    ):
        raise ValueError("Choose a larger Hetzner subnet for these worker pools")


def render(definition):
    """The preview and the runner share the exact same Terraform variable file."""
    design = Design.model_validate(definition["design"])
    env = {k: definition[k] for k in ("name", "project_id", "location", "image")}
    env["pools"] = [
        {
            "role": p["role"],
            "count": p["count"],
            "type": {"sku": p["type"]["sku"]},
            "slot": p.get("slot", 0),
            "consumer": p.get("consumer", definition.get("consumer", "core")),
        }
        for p in definition["pools"]
    ]
    env["design"] = design.model_dump(exclude={"layout", "ssh", "skip_collector"})
    payload = (
        json.dumps(env, indent=2, sort_keys=True)
        .replace("${", "$${")
        .replace("%{", "%%{")
    )
    text = f"xgpu_environment = <<XGPU\n{payload}\nXGPU\n"
    if design.ssh:
        text += "ssh_source_cidrs = " + json.dumps([design.ssh]) + "\n"
        if definition["kind"] == "kubespray":
            text += "api_source_cidrs = " + json.dumps([design.ssh]) + "\n"
    return text
