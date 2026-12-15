locals {
  env    = jsondecode(var.xgpu_environment)
  pool   = one([for p in local.env.pools : p if p.role == "vps"])
  prefix = "xgpu-${local.env.project_id}-${local.env.name}"
  lan    = try(local.env.design.mode == "private_lan", false)
  zones  = { fsn1 = "eu-central", nbg1 = "eu-central", hel1 = "eu-central", ash = "us-east", hil = "us-west", sin = "ap-southeast" }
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
  image        = var.restore_image != "" ? var.restore_image : local.env.image
  location     = local.env.location
  ssh_keys     = [hcloud_ssh_key.runner.id]
  firewall_ids = [hcloud_firewall.nodes.id]
  labels       = merge(local.labels, { "xgpu-role" = "vps" })

  dynamic "network" {
    for_each = local.lan ? [1] : []
    content {
      network_id = hcloud_network.lan[0].id
      ip         = cidrhost(local.env.design.subnet, 10 + count.index)
    }
  }
  depends_on = [hcloud_network_subnet.lan]

  # The image is a creation input. A later resize must not replace a restored disk.
  lifecycle {
    ignore_changes = [image]
  }

  public_net {
    ipv4_enabled = true
    ipv6_enabled = true
  }
}

resource "hcloud_network" "lan" {
  count    = local.lan ? 1 : 0
  name     = local.prefix
  ip_range = local.env.design.cidr
  labels   = local.labels
}

resource "hcloud_network_subnet" "lan" {
  count        = local.lan ? 1 : 0
  network_id   = hcloud_network.lan[0].id
  type         = "cloud"
  network_zone = local.zones[local.env.location]
  ip_range     = local.env.design.subnet
}
