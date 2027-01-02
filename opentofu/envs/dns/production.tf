locals {
  contabo_production_records = {
    tactical_heroes_api   = "api.tactical-heroes"
    tactical_heroes_admin = "tactical-heroes"
    dotnet_template_api   = "api.dotnet-template"
  }
}

resource "twc_dns_rr" "contabo_production" {
  for_each = {
    for pair in setproduct(keys(local.contabo_production_records), ["a", "b"]) :
    "${pair[0]}:${pair[1]}" => {
      name = local.contabo_production_records[pair[0]]
      node = pair[1]
    }
  }

  zone_id = data.twc_dns_zone.panixida_ru.id
  name    = each.value.name
  type    = "A"
  value   = var.contabo_gateway_addresses[each.value.node]
}

moved {
  from = twc_dns_rr.timeweb["tactical_heroes_api"]
  to   = twc_dns_rr.contabo_production["tactical_heroes_api:a"]
}

moved {
  from = twc_dns_rr.timeweb["tactical_heroes_admin"]
  to   = twc_dns_rr.contabo_production["tactical_heroes_admin:a"]
}

moved {
  from = twc_dns_rr.timeweb["dotnet_template_api"]
  to   = twc_dns_rr.contabo_production["dotnet_template_api:a"]
}
