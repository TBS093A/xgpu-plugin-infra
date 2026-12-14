locals {
  env           = jsondecode(var.xgpu_environment)
  control_plane = one([for p in local.env.pools : p if p.role == "control_plane"])
  workers       = one([for p in local.env.pools : p if p.role == "worker" && try(p.slot, 0) == 0])
  prefix        = "xgpu-${local.env.project_id}-${local.env.name}"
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
  api_source_cidrs = var.api_source_cidrs
}

resource "aws_instance" "control_plane" {
  count                  = local.control_plane.count
  ami                    = local.env.image
  instance_type          = local.control_plane.type.sku
  subnet_id              = module.network.subnet_id
  vpc_security_group_ids = [module.network.security_group_id]
  key_name               = module.network.key_name
  # Kubernetes routes pod traffic through the nodes
  source_dest_check = false

  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = { Name = "${local.prefix}-cp-${count.index}", "xgpu-role" = "control_plane" }
}

resource "aws_instance" "worker" {
  count                  = local.workers.count
  ami                    = local.env.image
  instance_type          = local.workers.type.sku
  subnet_id              = module.network.subnet_id
  vpc_security_group_ids = [module.network.security_group_id]
  key_name               = module.network.key_name
  source_dest_check      = false

  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = { Name = "${local.prefix}-w-${count.index}", "xgpu-role" = "worker", "xgpu-consumer" = try(local.workers.consumer, local.env.consumer, "core") }
}

# Keep legacy count-based worker addresses. Additional pools have stable per-slot keys.
locals {
  extra_workers = {
    for w in flatten([
      for p in local.env.pools : [
        for i in range(p.count) : { slot = try(p.slot, 0), index = i, sku = p.type.sku, consumer = try(p.consumer, "core") }
      ] if p.role == "worker" && try(p.slot, 0) > 0
    ]) : "${w.slot}-${w.index}" => w
  }
}

resource "aws_instance" "extra_worker" {
  for_each               = local.extra_workers
  ami                    = local.env.image
  instance_type          = each.value.sku
  subnet_id              = module.network.subnet_id
  vpc_security_group_ids = [module.network.security_group_id]
  key_name               = module.network.key_name
  source_dest_check      = false

  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = { Name = "${local.prefix}-p${each.value.slot}-${each.value.index}", "xgpu-role" = "worker", "xgpu-consumer" = each.value.consumer, "xgpu-pool" = tostring(each.value.slot) }
}
