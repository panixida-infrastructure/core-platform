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

variable "kubernetes_gateway_public_ipv4" {
  description = "Timeweb Envoy Gateway IPv4 address."
  type        = string
  nullable    = false

  validation {
    condition     = can(cidrnetmask("${var.kubernetes_gateway_public_ipv4}/32"))
    error_message = "Expected the Timeweb gateway IPv4 address."
  }
}

variable "contabo_gateway_addresses" {
  type      = object({ a = string, b = string })
  sensitive = true
  nullable  = false

  validation {
    condition = (
      var.contabo_gateway_addresses.a != var.contabo_gateway_addresses.b &&
      alltrue([for ip in var.contabo_gateway_addresses : can(cidrnetmask("${ip}/32"))])
    )
    error_message = "Expected two distinct gateway IPv4 addresses."
  }
}

provider "twc" {
  token = var.twc_token
}
