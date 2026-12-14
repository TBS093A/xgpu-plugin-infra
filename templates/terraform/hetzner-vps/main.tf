locals {
  env    = jsondecode(var.xgpu_environment)
  pool   = one([for p in local.env.pools : p if p.role == "vps"])
  prefix = "xgpu-${local.env.project_id}-${local.env.name}"
  labels = {
    "xgpu-project"     = tostring(local.env.project_id)
    "xgpu-environment" = local.env.name
  }
}

resource "hcloud_ssh_key" "runner" {
  name       = "${local.prefix}-runner"
  public_key = var.ssh_public_key
  labels     = local.labels
}

resource "hcloud_firewall" "nodes" {
  name   = "${local.prefix}-nodes"
  labels = local.labels

  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "22"
    source_ips = var.ssh_source_cidrs
  }

  rule {
    direction  = "in"
    protocol   = "icmp"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
}

resource "hcloud_server" "node" {
  count        = local.pool.count
  name         = "${local.prefix}-${count.index}"
  server_type  = local.pool.type.sku
  image        = local.env.image
  location     = local.env.location
  ssh_keys     = [hcloud_ssh_key.runner.id]
  firewall_ids = [hcloud_firewall.nodes.id]
  labels       = merge(local.labels, { "xgpu-role" = "vps" })

  public_net {
    ipv4_enabled = true
    ipv6_enabled = true
  }
}
