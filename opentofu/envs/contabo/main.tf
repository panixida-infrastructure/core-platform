variable "ssh_public_key" {
  description = "OpenSSH Ed25519 public key for the cluster administrator."
  type        = string
  sensitive   = true
  nullable    = false

  validation {
    condition     = can(regex("^ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}( [^\\r\\n]+)?$", trimspace(var.ssh_public_key)))
    error_message = "Provide a single OpenSSH Ed25519 public key."
  }
}

data "contabo_image" "ubuntu" {
  id = "f5193fe6-d547-4726-9271-cdb2819833fd"

  lifecycle {
    postcondition {
      condition     = self.standard_image && self.name == "ubuntu-26.04" && self.version == "26.04" && self.os_type == "Linux"
      error_message = "Contabo must return the standard Ubuntu 26.04 Linux image."
    }
  }
}

resource "contabo_secret" "admin_ssh" {
  name  = "panixida-vps-pilot-admin"
  type  = "ssh"
  value = trimspace(var.ssh_public_key)
}

moved {
  from = contabo_instance.node_a
  to   = contabo_instance.node["a"]
}

resource "contabo_instance" "node" {
  for_each = toset(["a", "b", "c"])

  display_name = "panixida-k0s-${each.key}"
  product_id   = "V154" # Cloud VPS 6, 200 GB SSD
  region       = "EU"
  period       = 1
  image_id     = data.contabo_image.ubuntu.id
  default_user = "admin"
  ssh_keys     = [tonumber(contabo_secret.admin_ssh.id)]

  lifecycle {
    prevent_destroy = true
  }
}
