import json

import pytest
from test_template_runner import BUILT, CLUSTER

from xgpu_infra import designer, provisioned, workspace

NAT = {
    "mode": "nat",
    "cidr": "10.43.0.0/16",
    "subnet": "10.43.0.0/20",
    "edge": "10.43.16.0/24",
    "ssh": "203.0.113.5/32",
    "layout": {"edge": [48, 96]},
}


def test_designer_contract_and_bastion():
    spec = workspace.specification(
        {
            "environment": "dev",
            "profile": "main",
            "sku": "gpu",
            "count": 2,
            "image": "ami-12345678",
            "design": json.dumps(NAT),
        }
    )
    spec.design.check("aws", "vps", 2, 0)
    definition = {**CLUSTER, "provider": "aws", "design": NAT}
    hcl = designer.render(definition)
    assert 'ssh_source_cidrs = ["203.0.113.5/32"]' in hcl
    assert "layout" not in hcl and "10.43.16.0/24" in hcl
    outputs = provisioned.Outputs.model_validate(
        {
            **BUILT,
            "network": {
                **BUILT["network"],
                "provider": "aws",
                "jump_address": "198.51.100.10",
            },
        }
    )
    inventory = provisioned.ansible_inventory(
        definition, "aws-kubespray", outputs, cluster=True
    )
    assert "ubuntu@198.51.100.10" in inventory["all"]["vars"]["ansible_ssh_common_args"]


@pytest.mark.parametrize(
    "changes",
    [
        {"edge": "10.43.1.0/24"},
        {"subnet": "10.99.0.0/24"},
        {"ssh": ""},
        {"ssh": "0.0.0.0/0"},
    ],
)
def test_nat_requires_separate_subnets_and_restricted_access(changes):
    with pytest.raises(ValueError):
        designer.Design.model_validate({**NAT, **changes}).check("aws", "vps", 1, 0)
