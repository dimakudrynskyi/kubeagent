variable "region" {
  description = "AWS region. The project account is pinned by SCP to eu-north-1 (ADR-001)."
  type        = string
  default     = "eu-north-1"
}

variable "az" {
  description = "Availability zone for both nodes (same AZ avoids cross-AZ traffic charges)."
  type        = string
  default     = "eu-north-1a"
}

variable "allowed_cidrs" {
  description = <<-EOT
    CIDRs allowed to reach SSH (22), Kubernetes API (6443) and HTTP(S) ingress (80/443).
    The operator's ISP rotates egress IPs between connections, so a /32 allowlist is not usable;
    default is open to the internet and security relies on SSH keys, ServiceAccount tokens and
    basic auth on the ingress (ADR-010). Tighten to known CIDRs when possible.
  EOT
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "instance_type" {
  description = "Instance type for both nodes. m7i-flex.large (2 vCPU / 8 GiB) is within the free-plan allow list."
  type        = string
  default     = "m7i-flex.large"
}

variable "root_volume_gb" {
  description = "Root EBS gp3 volume size per node."
  type        = number
  default     = 40
}

variable "ssh_public_key_path" {
  description = "Path to the operator's SSH public key."
  type        = string
  default     = "~/.ssh/kpi-thesis.pub"
}

variable "k3s_version" {
  description = "k3s release installed on both nodes."
  type        = string
  default     = "v1.37.1+k3s1"
}
