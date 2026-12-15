output "inventory" {
  description = "The hosts of this stack, in the plugin's inventory contract."
  value = concat(
    [
      for i in aws_instance.control_plane : {
        name            = i.tags["Name"]
        external_uid    = "aws-${i.id}"
        address         = coalesce(i.public_ip, i.private_ip)
        private_address = i.private_ip
        role            = "control_plane"
        sku             = i.instance_type
      }
    ],
    [
      for i in aws_instance.worker : {
        name            = i.tags["Name"]
        external_uid    = "aws-${i.id}"
        address         = coalesce(i.public_ip, i.private_ip)
        private_address = i.private_ip
        role            = "worker"
        sku             = i.instance_type
      }
    ],
    [
      for k, i in aws_instance.extra_worker : {
        name            = i.tags["Name"]
        external_uid    = "aws-${i.id}"
        address         = coalesce(i.public_ip, i.private_ip)
        private_address = i.private_ip
        role            = "worker"
        slot            = local.extra_workers[k].slot
        sku             = i.instance_type
      }
    ],
  )
}

output "network" {
  value = {
    provider     = "aws"
    jump_address = module.network.jump_address
    location     = local.env.location
    domain       = "aws/${local.env.location}/${module.network.vpc_id}"
  }
}
