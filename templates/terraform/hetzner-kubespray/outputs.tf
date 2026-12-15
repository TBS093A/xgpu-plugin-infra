output "inventory" {
  description = "The hosts of this stack, in the plugin's inventory contract."
  value = concat(
    [
      for i, s in hcloud_server.control_plane : {
        name            = s.name
        external_uid    = "hcloud-${s.id}"
        address         = s.ipv4_address
        private_address = cidrhost(local.subnet, 10 + i)
        role            = "control_plane"
        sku             = s.server_type
      }
    ],
    [
      for i, s in hcloud_server.worker : {
        name            = s.name
        external_uid    = "hcloud-${s.id}"
        address         = s.ipv4_address
        private_address = cidrhost(local.subnet, 256 + i)
        role            = "worker"
        sku             = s.server_type
      }
    ],
    [
      for k, s in hcloud_server.extra_worker : {
        name            = s.name
        external_uid    = "hcloud-${s.id}"
        address         = s.ipv4_address
        private_address = cidrhost(local.subnet, 256 + 200 * local.extra_workers[k].slot + local.extra_workers[k].index)
        role            = "worker"
        slot            = local.extra_workers[k].slot
        sku             = s.server_type
      }
    ],
  )
}

output "network" {
  value = {
    provider = "hetzner"
    location = local.env.location
    domain   = "hetzner/${local.env.location}/network-${hcloud_network.cluster.id}"
  }
}
