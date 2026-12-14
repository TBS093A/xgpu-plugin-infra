output "inventory" {
  description = "The hosts of this stack, in the plugin's inventory contract."
  value = [
    for s in hcloud_server.node : {
      name            = s.name
      external_uid    = "hcloud-${s.id}"
      address         = s.ipv4_address
      private_address = s.ipv4_address
      role            = "vps"
      sku             = s.server_type
    }
  ]
}

output "network" {
  value = {
    provider = "hetzner"
    location = local.env.location
    domain   = "hetzner/${local.env.location}/public"
  }
}
