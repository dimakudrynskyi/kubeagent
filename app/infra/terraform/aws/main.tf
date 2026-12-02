# Two-node k3s cluster in the default VPC of the project account.
# node-1 (server, role=control): control plane + observability + chaos-mesh controller
# node-2 (agent,  role=workload): Online Boutique + load generator + frontend-proxy

data "aws_vpc" "default" {
  default = true
}

data "aws_subnet" "default_az" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = var.az
  default_for_az    = true
}

data "aws_ssm_parameter" "ubuntu_2404" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

resource "aws_key_pair" "operator" {
  key_name   = "kpi-thesis-operator"
  public_key = file(pathexpand(var.ssh_public_key_path))
}

resource "aws_security_group" "k3s" {
  name        = "kpi-k3s"
  description = "k3s nodes: operator access from allowed_cidr, unrestricted intra-cluster traffic"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "SSH from operator"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  ingress {
    description = "Kubernetes API from operator"
    from_port   = 6443
    to_port     = 6443
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  ingress {
    description = "HTTP ingress from operator"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  ingress {
    description = "HTTPS ingress from operator"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  ingress {
    description = "All traffic between cluster nodes"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    self        = true
  }

  egress {
    description = "All outbound"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "kpi-k3s" }
}

resource "random_password" "k3s_token" {
  length  = 48
  special = false
}

resource "aws_eip" "server" {
  domain = "vpc"
  tags   = { Name = "kpi-k3s-server" }
}

locals {
  bootstrap = "${path.module}/../../scripts/bootstrap-k3s.sh"
}

resource "aws_instance" "server" {
  ami                         = data.aws_ssm_parameter.ubuntu_2404.value
  instance_type               = var.instance_type
  subnet_id                   = data.aws_subnet.default_az.id
  vpc_security_group_ids      = [aws_security_group.k3s.id]
  key_name                    = aws_key_pair.operator.key_name
  associate_public_ip_address = true

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_volume_gb
    encrypted   = true
  }

  user_data = templatefile(local.bootstrap, {
    role        = "server"
    k3s_version = var.k3s_version
    k3s_token   = random_password.k3s_token.result
    server_ip   = ""
    tls_san     = aws_eip.server.public_ip
  })
  user_data_replace_on_change = false

  tags = { Name = "kpi-k3s-server", Role = "control" }
}

resource "aws_eip_association" "server" {
  instance_id   = aws_instance.server.id
  allocation_id = aws_eip.server.id
}

resource "aws_instance" "agent" {
  ami                         = data.aws_ssm_parameter.ubuntu_2404.value
  instance_type               = var.instance_type
  subnet_id                   = data.aws_subnet.default_az.id
  vpc_security_group_ids      = [aws_security_group.k3s.id]
  key_name                    = aws_key_pair.operator.key_name
  associate_public_ip_address = true

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_volume_gb
    encrypted   = true
  }

  user_data = templatefile(local.bootstrap, {
    role        = "agent"
    k3s_version = var.k3s_version
    k3s_token   = random_password.k3s_token.result
    server_ip   = aws_instance.server.private_ip
    tls_san     = ""
  })
  user_data_replace_on_change = false

  tags = { Name = "kpi-k3s-agent", Role = "workload" }
}
