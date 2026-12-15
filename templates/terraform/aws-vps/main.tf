locals {
  env    = jsondecode(var.xgpu_environment)
  pool   = one([for p in local.env.pools : p if p.role == "vps"])
  prefix = "xgpu-${local.env.project_id}-${local.env.name}"
  tags = {
    "xgpu-project"     = tostring(local.env.project_id)
    "xgpu-environment" = local.env.name
  }
}

module "network" {
  source           = "../modules/aws-network"
  name             = local.prefix
  image            = local.env.image
  cidr             = try(local.env.design.cidr, "10.43.0.0/16")
  node_cidr        = try(local.env.design.subnet, null)
  edge_cidr        = try(local.env.design.mode == "nat" ? local.env.design.edge : null, null)
  ssh_public_key   = var.ssh_public_key
  ssh_source_cidrs = var.ssh_source_cidrs
}

resource "aws_instance" "node" {
  count                  = local.pool.count
  ami                    = local.env.image
  instance_type          = local.pool.type.sku
  subnet_id              = module.network.subnet_id
  vpc_security_group_ids = [module.network.security_group_id]
  key_name               = module.network.key_name

  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = { Name = "${local.prefix}-${count.index}", "xgpu-role" = "vps" }
}
