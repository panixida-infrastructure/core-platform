data "twc_dns_zone" "panixida_ru" {
  name = "panixida.ru"
}

locals {
  timeweb_records = {
    identity                  = "identity"
    secrets                   = "secrets"
    grafana                   = "grafana"
    argocd                    = "argocd"
    k8s                       = "k8s"
    kargo                     = "kargo"
    sonar                     = "sonar"
    dotnet_template_api       = "api.dotnet-template"
    dotnet_template_api_dev   = "dev.api.dotnet-template"
    tactical_heroes_api       = "api.tactical-heroes"
    tactical_heroes_api_dev   = "dev.api.tactical-heroes"
    tactical_heroes_admin     = "tactical-heroes"
    tactical_heroes_admin_dev = "dev.tactical-heroes"
    universal_parser_demo     = "universal-parser"
  }
}

resource "twc_dns_rr" "timeweb" {
  for_each = local.timeweb_records

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = each.value
  type    = "A"
  value   = var.kubernetes_gateway_public_ipv4
}

resource "twc_dns_rr" "contabo_identity" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "identity.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_kargo" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "kargo.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_rustfs" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "rustfs.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_openbao" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "secrets.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_grafana" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "grafana.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_argocd" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "argocd.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_headlamp" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "k8s.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_argocd" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "argocd.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_sonar" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "sonar.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_s3" {
  for_each = toset(["a", "b"])

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "s3"
  type    = "A"
  value   = var.contabo_gateway_addresses[each.key]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_vpn" {
  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "vpn.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses["a"]

  lifecycle {
    prevent_destroy = true
  }
}

resource "twc_dns_rr" "contabo_wg" {
  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = "wg.contabo"
  type    = "A"
  value   = var.contabo_gateway_addresses["a"]

  lifecycle {
    prevent_destroy = true
  }
}

output "timeweb_gateway_ipv4" {
  value     = var.kubernetes_gateway_public_ipv4
  sensitive = true
}

output "dns_records" {
  value = merge(
    { for key, name in local.timeweb_records : key => "${name}.panixida.ru" },
    {
      contabo_identity = "identity.contabo.panixida.ru"
      contabo_kargo    = "kargo.contabo.panixida.ru"
      contabo_rustfs   = "rustfs.contabo.panixida.ru"
      contabo_openbao  = "secrets.contabo.panixida.ru"
      contabo_grafana  = "grafana.contabo.panixida.ru"
      contabo_argocd   = "argocd.contabo.panixida.ru"
      contabo_headlamp = "k8s.contabo.panixida.ru"
      contabo_sonar    = "sonar.contabo.panixida.ru"
      contabo_s3       = "s3.panixida.ru"
      contabo_vpn      = "vpn.contabo.panixida.ru"
      contabo_wg       = "wg.contabo.panixida.ru"
    }
  )
}
