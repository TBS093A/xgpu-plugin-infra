locals {
  env           = jsondecode(var.xgpu_environment)
  control_plane = one([for p in local.env.pools : p if p.role == "control_plane"])
  workers       = one([for p in local.env.pools : p if p.role == "worker" && try(p.slot, 0) == 0])
  prefix        = "xgpu-${local.env.project_id}-${local.env.name}"
  subnet        = try(local.env.design.subnet, "10.42.0.0/20")
  labels = {
    "xgpu-project"     = tostring(local.env.project_id)
    "xgpu-environment" = local.env.name
  }
  # Hetzner network zones of its locations
  zones = {
    fsn1 = "eu-central"
    nbg1 = "eu-central"
    hel1 = "eu-central"
    ash  = "us-east"
    hil  = "us-west"
    sin  = "ap-southeast"
  }
}

resource "hcloud_network" "cluster" {
  name     = local.prefix
  ip_range = try(local.env.design.cidr, "10.42.0.0/16")
  labels   = local.labels
}

resource "hcloud_network_subnet" "nodes" {
  network_id   = hcloud_network.cluster.id
  type         = "cloud"
  network_zone = local.zones[local.env.location]
  ip_range     = local.subnet
}

resource "hcloud_ssh_key" "runner" {
  name       = "${local.prefix}-runner"
  public_key = var.ssh_public_key
  labels     = local.labels
}

# Applies to the public interfaces only: traffic on the private network stays open between nodes.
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
    protocol   = "tcp"
    port       = "6443"
    source_ips = var.api_source_cidrs
  }

  rule {
    direction  = "in"
    protocol   = "icmp"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
}

resource "hcloud_server" "control_plane" {
  count        = local.control_plane.count
  name         = "${local.prefix}-cp-${count.index}"
  server_type  = local.control_plane.type.sku
  image        = local.env.image
  location     = local.env.location
  ssh_keys     = [hcloud_ssh_key.runner.id]
  firewall_ids = [hcloud_firewall.nodes.id]
  labels       = merge(local.labels, { "xgpu-role" = "control_plane" })

  network {
    network_id = hcloud_network.cluster.id
    ip         = cidrhost(local.subnet, 10 + count.index)
  }

  depends_on = [hcloud_network_subnet.nodes]
}

resource "hcloud_server" "worker" {
  count        = local.workers.count
  name         = "${local.prefix}-w-${count.index}"
  server_type  = local.workers.type.sku
  image        = local.env.image
  location     = local.env.location
  ssh_keys     = [hcloud_ssh_key.runner.id]
  firewall_ids = [hcloud_firewall.nodes.id]
  labels       = merge(local.labels, { "xgpu-role" = "worker", "xgpu-consumer" = try(local.workers.consumer, local.env.consumer, "core") })

  network {
    network_id = hcloud_network.cluster.id
    ip         = cidrhost(local.subnet, 256 + count.index)
  }

  depends_on = [hcloud_network_subnet.nodes]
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

resource "hcloud_server" "extra_worker" {
  for_each     = local.extra_workers
  name         = "${local.prefix}-p${each.value.slot}-${each.value.index}"
  server_type  = each.value.sku
  image        = local.env.image
  location     = local.env.location
  ssh_keys     = [hcloud_ssh_key.runner.id]
  firewall_ids = [hcloud_firewall.nodes.id]
  labels       = merge(local.labels, { "xgpu-role" = "worker", "xgpu-consumer" = each.value.consumer, "xgpu-pool" = tostring(each.value.slot) })

  network {
    network_id = hcloud_network.cluster.id
    ip         = cidrhost(local.subnet, 256 + 200 * each.value.slot + each.value.index)
  }

  depends_on = [hcloud_network_subnet.nodes]
}
