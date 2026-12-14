variable "node_cidr" {
  type    = string
  default = null
}

variable "edge_cidr" {
  type    = string
  default = null
}

variable "image" {
  type = string
}

locals {
  nat = var.edge_cidr != null
}

resource "aws_subnet" "edge" {
  count             = local.nat ? 1 : 0
  vpc_id            = aws_vpc.this.id
  cidr_block        = var.edge_cidr
  availability_zone = aws_subnet.nodes.availability_zone
  tags              = { Name = "${var.name}-edge" }
}

resource "aws_route_table_association" "edge" {
  count          = local.nat ? 1 : 0
  subnet_id      = aws_subnet.edge[0].id
  route_table_id = aws_route_table.public.id
}

resource "aws_eip" "nat" {
  count  = local.nat ? 1 : 0
  domain = "vpc"
  tags   = { Name = "${var.name}-nat" }
}

resource "aws_nat_gateway" "egress" {
  count         = local.nat ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.edge[0].id
  depends_on    = [aws_route_table_association.edge]
  tags          = { Name = var.name }
}

resource "aws_route_table" "private" {
  count  = local.nat ? 1 : 0
  vpc_id = aws_vpc.this.id
  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.egress[0].id
  }
  tags = { Name = "${var.name}-private" }
}

data "aws_ami" "jump" {
  count = local.nat ? 1 : 0
  filter {
    name   = "image-id"
    values = [var.image]
  }
}

resource "aws_security_group" "jump" {
  count       = local.nat ? 1 : 0
  name        = "${var.name}-jump"
  description = "Runner access to private nodes"
  vpc_id      = aws_vpc.this.id
  ingress {
    description = "Runner SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = var.ssh_source_cidrs
  }
  egress {
    description = "Forward SSH to private nodes"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [aws_subnet.nodes.cidr_block]
  }
}

resource "aws_instance" "jump" {
  count                       = local.nat ? 1 : 0
  ami                         = var.image
  instance_type               = data.aws_ami.jump[0].architecture == "arm64" ? "t4g.micro" : "t3.micro"
  subnet_id                   = aws_subnet.edge[0].id
  vpc_security_group_ids      = [aws_security_group.jump[0].id]
  associate_public_ip_address = true
  key_name                    = aws_key_pair.runner.key_name
  metadata_options {
    http_tokens = "required"
  }
  root_block_device {
    encrypted   = true
    volume_type = "gp3"
  }
  tags = { Name = "${var.name}-jump" }
}

output "jump_address" {
  value = one(aws_instance.jump[*].public_ip)
}
