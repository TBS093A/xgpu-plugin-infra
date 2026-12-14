# One VPC with a configurable node subnet, the runner's key pair and the node security group, shared by the
# AWS stacks. Inside the VPC every node reaches every other node; from outside only SSH (and,
# for clusters, the Kubernetes API) is open.

terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "name" {
  type = string
}

variable "ssh_public_key" {
  type = string
}

variable "ssh_source_cidrs" {
  type = list(string)
}

variable "api_source_cidrs" {
  description = "Where 6443 is accepted from; empty: the Kubernetes API stays closed."
  type        = list(string)
  default     = []
}

variable "cidr" {
  type    = string
  default = "10.43.0.0/16"
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "this" {
  cidr_block           = var.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = var.name }
}

resource "aws_subnet" "nodes" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = coalesce(var.node_cidr, cidrsubnet(var.cidr, min(4, 28 - tonumber(split("/", var.cidr)[1])), 0))
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = !local.nat
  tags                    = { Name = "${var.name}-nodes" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }

  tags = { Name = var.name }
}

resource "aws_route_table_association" "nodes" {
  subnet_id      = aws_subnet.nodes.id
  route_table_id = local.nat ? aws_route_table.private[0].id : aws_route_table.public.id
}

resource "aws_key_pair" "runner" {
  key_name   = "${var.name}-runner"
  public_key = var.ssh_public_key
}

resource "aws_security_group" "nodes" {
  name        = "${var.name}-nodes"
  description = "xgpu nodes of ${var.name}"
  vpc_id      = aws_vpc.this.id

  ingress {
    description = "SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = var.ssh_source_cidrs
  }

  dynamic "ingress" {
    for_each = length(var.api_source_cidrs) > 0 ? [1] : []
    content {
      description = "Kubernetes API"
      from_port   = 6443
      to_port     = 6443
      protocol    = "tcp"
      cidr_blocks = var.api_source_cidrs
    }
  }

  ingress {
    description = "Inside the VPC"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [var.cidr]
  }

  # Nodes fetch OS packages, NVIDIA drivers, Kubespray's images and the agent from the internet:
  # open egress is intended. Ingress stays limited to SSH, the API and the VPC.
  #trivy:ignore:AVD-AWS-0104
  #trivy:ignore:AWS-0104
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

output "subnet_id" {
  value = aws_subnet.nodes.id
}

output "security_group_id" {
  value = aws_security_group.nodes.id
}

output "key_name" {
  value = aws_key_pair.runner.key_name
}

output "vpc_id" {
  value = aws_vpc.this.id
}
