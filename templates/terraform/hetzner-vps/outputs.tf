output "inventory" {
  description = "The hosts of this stack, in the plugin's inventory contract."
  value = [
    for i, s in hcloud_server.node : {
      name            = s.name
      external_uid    = "hcloud-${s.id}"
      address         = s.ipv4_address
      private_address = local.lan ? cidrhost(local.env.design.subnet, 10 + i) : s.ipv4_address
      role            = "vps"
      sku             = s.server_type
    }
  ]
}

output "network" {
  value = {
    provider = "hetzner"
    location = local.env.location
    domain   = local.lan ? "hetzner/${local.env.location}/network-${hcloud_network.lan[0].id}" : "hetzner/${local.env.location}/public"
  }
}
