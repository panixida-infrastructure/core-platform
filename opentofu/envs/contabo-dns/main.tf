terraform {
  required_version = ">= 1.10.0"

  required_providers {
    twc = {
      source  = "tf.timeweb.cloud/timeweb-cloud/timeweb-cloud"
      version = "~> 1.8.4"
    }
  }
}

variable "twc_token" {
  type      = string
  sensitive = true
  nullable  = false
}

variable "gateway_addresses" {
  type      = object({ a = string, b = string })
  sensitive = true
  nullable  = false

  validation {
    condition = (
      var.gateway_addresses.a != var.gateway_addresses.b &&
      alltrue([for ip in var.gateway_addresses : can(cidrnetmask("${ip}/32"))])
    )
    error_message = "Expected two distinct gateway IPv4 addresses."
  }
}

provider "twc" {
  token = var.twc_token
}

data "twc_dns_zone" "panixida_ru" {
  name = "panixida.ru"
}

resource "twc_dns_rr" "identity" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "identity.contabo"
  type    = "A"
  value   = var.gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}
