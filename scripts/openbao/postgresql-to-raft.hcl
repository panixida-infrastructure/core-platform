storage_source "postgresql" {
  table = "openbao_kv_store"
  skip_create_table = "true"
}

storage_destination "raft" {
  path = "/openbao/data"
  node_id = "openbao-0"
}

cluster_addr = "https://openbao-0.openbao-internal.secrets.svc.cluster.local:8201"
