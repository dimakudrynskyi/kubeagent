output "server_public_ip" {
  description = "Elastic IP of the k3s server (Kubernetes API, SSH, ingress)."
  value       = aws_eip.server.public_ip
}

output "server_private_ip" {
  value = aws_instance.server.private_ip
}

output "agent_private_ip" {
  value = aws_instance.agent.private_ip
}

output "instance_ids" {
  value = {
    server = aws_instance.server.id
    agent  = aws_instance.agent.id
  }
}

output "ssh_server" {
  value = "ssh -i ~/.ssh/kpi-thesis ubuntu@${aws_eip.server.public_ip}"
}
