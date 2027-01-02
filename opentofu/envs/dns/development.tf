locals {
  contabo_development_records = {
    tactical_heroes_api_dev   = "dev.api.tactical-heroes"
    tactical_heroes_admin_dev = "dev.tactical-heroes"
    dotnet_template_api_dev   = "dev.api.dotnet-template"
  }
}

resource "twc_dns_rr" "contabo_development" {
  for_each = {
    for pair in setproduct(keys(local.contabo_development_records), ["a", "b"]) :
    "${pair[0]}:${pair[1]}" => {
      name = local.contabo_development_records[pair[0]]
      node = pair[1]
    }
  }

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = each.value.name
  type    = "A"
  value   = var.contabo_gateway_addresses[each.value.node]
}

moved {
  from = twc_dns_rr.timeweb["tactical_heroes_api_dev"]
  to   = twc_dns_rr.contabo_development["tactical_heroes_api_dev:a"]
}

moved {
  from = twc_dns_rr.timeweb["tactical_heroes_admin_dev"]
  to   = twc_dns_rr.contabo_development["tactical_heroes_admin_dev:a"]
}

moved {
  from = twc_dns_rr.timeweb["dotnet_template_api_dev"]
  to   = twc_dns_rr.contabo_development["dotnet_template_api_dev:a"]
}
