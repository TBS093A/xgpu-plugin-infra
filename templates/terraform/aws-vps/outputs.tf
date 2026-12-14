output "inventory" {
  description = "The hosts of this stack, in the plugin's inventory contract."
  value = [
    for i in aws_instance.node : {
      name            = i.tags["Name"]
      external_uid    = "aws-${i.id}"
      address         = i.public_ip
      private_address = i.private_ip
      role            = "vps"
      sku             = i.instance_type
    }
  ]
}

output "network" {
  value = {
    provider = "aws"
    location = local.env.location
    domain   = "aws/${local.env.location}/${module.network.vpc_id}"
  }
}
