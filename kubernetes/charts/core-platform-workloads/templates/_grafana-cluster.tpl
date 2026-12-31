{{- define "core-platform.clusterDashboards" -}}
{{- $result := dict -}}
{{- range $file, $json := include "core-platform.dashboards" . | fromYaml -}}
  {{- $json = $json | replace "Managed PostgreSQL" "PostgreSQL" | replace "Managed Valkey" "Valkey" | replace "Timeweb bundle" "Provider bundle" -}}
  {{- $json = $json | replace "linux-node-exporter|timeweb-dbaas-node|timeweb-kubernetes-node" "linux-node-exporter" -}}
  {{- if eq $file "valkey-managed.json" -}}
    {{- $json = $json | replace "timeweb-dbaas-valkey-node" "linux-node-exporter" | replace "timeweb-dbaas-valkey" "valkey" -}}
  {{- else if eq $file "kubernetes-control-plane.json" -}}
    {{- $json = $json | replace "timeweb-kubernetes-node" "linux-node-exporter" | replace "timeweb-kubernetes-apiserver" "kubernetes-apiserver" -}}
  {{- end -}}
  {{- $dashboard := mustFromJson $json -}}
  {{- if eq $file "observability-pipeline.json" -}}
    {{- $_ := include "core-platform.clusterPipelineDashboard" $dashboard -}}
  {{- end -}}
  {{- $panels := list -}}
  {{- range $panel := $dashboard.panels -}}
    {{- $id := int $panel.id -}}
    {{- if eq $file "core-platform-overview.json" -}}
      {{- if has $id (list 1 7) -}}
        {{- $_ := set $panel "title" (replace "Public" "Private" $panel.title) -}}
      {{- else if eq $id 10 -}}
        {{- $_ := set $panel "description" "Version data requires the infrastructure release monitor." -}}
      {{- else if eq $id 15 -}}
        {{- $_ := set $panel.options "content" "Release inventory requires the release monitor. Endpoint checks run against the private gateway." -}}
      {{- end -}}
    {{- else if eq $file "postgresql-managed.json" -}}
      {{- if ge $id 34 -}}
        {{- if ne $id 45 }}{{ continue }}{{ end -}}
        {{- $_ := set $panel "title" "CloudNativePG backups" -}}
        {{- $_ := set $panel "gridPos" (dict "x" 0 "y" 81 "w" 24 "h" 4) -}}
        {{- $_ := set $panel.options "content" "Off-site PostgreSQL backups have not been configured yet. Replicas do not provide point-in-time recovery." -}}
      {{- end -}}
      {{- range $q := $panel.targets -}}
        {{- $expr := $q.expr | replace "timeweb-dbaas-postgres" "cloudnativepg" -}}
        {{- $expr = $expr | replace "pg_stat_database_" "cnpg_pg_stat_database_" | replace "pg_database_size_bytes" "cnpg_pg_database_size_bytes" -}}
        {{- $expr = $expr | replace "pg_stat_activity_count" "cnpg_backends_total" | replace "pg_stat_activity_max_tx_duration" "cnpg_backends_max_tx_duration_seconds" -}}
        {{- $expr = $expr | replace "pg_up{" "cnpg_collector_up{" | replace "pg_exporter_last_scrape_error" "cnpg_collector_last_collection_error" -}}
        {{- $expr = $expr | replace "pg_replication_lag_seconds" "cnpg_pg_replication_lag" | replace "pg_scrape_collector_duration_seconds" "cnpg_collector_collection_duration_seconds" -}}
        {{- $expr = $expr | replace "pg_wal_size_bytes{" "cnpg_collector_pg_wal{value=\"size\"," | replace "pg_locks_count" "cnpg_locks_count" -}}
        {{- $expr = $expr | replace "cnpg_pg_stat_database_active_time_seconds_total" "cnpg_session_active_seconds_total" -}}
        {{- if eq $id 3 -}}
          {{- $expr = "100 * sum by (service_instance_id) (cnpg_backends_total{service_name=\"cloudnativepg\"}) / max by (service_instance_id) (cnpg_pg_settings_setting{service_name=\"cloudnativepg\",name=\"max_connections\"})" -}}
        {{- else if eq $id 16 -}}
          {{- $expr = "sum by (datname) (cnpg_backends_total{service_name=\"cloudnativepg\",datname!~\"template.*\"})" -}}
        {{- end -}}
        {{- if has $id (list 5 7 9 15 19 20 21 22 29 30 31 32 33) -}}
          {{- $expr = replace "service_name=\"cloudnativepg\"" "service_name=\"cloudnativepg\",postgres_role=\"primary\"" $expr -}}
        {{- end -}}
        {{- $_ := set $q "expr" $expr -}}
        {{- if has $id (list 1 2 3 10 23 24) -}}
          {{- $_ := set $q "legendFormat" "{{service_instance_id}}" -}}
        {{- end -}}
      {{- end -}}
    {{- else if eq $file "valkey-managed.json" -}}
      {{- if eq $id 14 -}}
        {{- $hits := `rate(redis_keyspace_hits_total{service_name="valkey"}[5m])` -}}
        {{- $lookups := printf "(%s + rate(redis_keyspace_misses_total{service_name=\"valkey\"}[5m]))" $hits -}}
        {{- $healthy := `(redis_up{service_name="valkey"} == 1)` -}}
        {{- $ratio := printf "(100 * %s / (%s > 0) and on(service_instance_id) %s)" $hits $lookups $healthy -}}
        {{- $idle := printf "(-1 + 0 * (%s == 0) and on(service_instance_id) %s)" $lookups $healthy -}}
        {{- $missing := `(-2 + 0 * up{service_name="valkey"})` -}}
        {{- $expr := printf "%s or on(service_instance_id) %s or on(service_instance_id) %s or on() vector(-2)" $ratio $idle $missing -}}
        {{- $mapping := dict "type" "value" "options" (dict "-1" (dict "text" "No cache lookups" "color" "gray") "-2" (dict "text" "Metrics unavailable" "color" "orange")) -}}
        {{- $_ := set $panel "type" "stat" -}}
        {{- $_ := set $panel "description" "Hit ratio per Valkey instance over the last five minutes. A healthy instance with no hits or misses displays No cache lookups." -}}
        {{- $_ := set $panel "options" (dict "graphMode" "none" "textMode" "value_and_name" "reduceOptions" (dict "calcs" (list "lastNotNull") "values" false)) -}}
        {{- $_ := set $panel "fieldConfig" (dict "defaults" (dict "unit" "percent" "mappings" (list $mapping)) "overrides" (list)) -}}
        {{- $_ := set $panel "targets" (list (dict "refId" "A" "expr" $expr "legendFormat" "{{service_instance_id}}" "instant" true "range" false)) -}}
        {{- $panels = append $panels $panel -}}
        {{- continue -}}
      {{- else if eq $id 29 -}}
        {{- $_ := set $panel.options "content" "Both Valkey instances report INFO over TLS. Host panels cover all Kubernetes nodes. Sentinel manages failover." -}}
      {{- end -}}
      {{- range $q := $panel.targets -}}
        {{- if contains "linux-node-exporter" $q.expr -}}
          {{- $_ := set $q "legendFormat" (printf "{{service_instance_id}} %s" $q.legendFormat) -}}
        {{- else if not (contains "sum(" $q.expr) -}}
          {{- $_ := set $q "legendFormat" (printf "{{service_instance_id}} %s" (default "" $q.legendFormat)) -}}
        {{- end -}}
      {{- end -}}
    {{- else if eq $file "kubernetes-control-plane.json" -}}
      {{- if eq $id 6 -}}
        {{- $_ := set $panel "title" "API metrics age" -}}
        {{- $_ := set $panel "description" "Age of the oldest API server sample in seconds." -}}
        {{- $_ := set (first $panel.targets) "expr" "time() - min(timestamp(process_start_time_seconds{service_name=\"kubernetes-apiserver\"}))" -}}
      {{- else if eq $id 12 -}}
        {{- $_ := set (first $panel.targets) "expr" `topk(12, max by (group, resource) (apiserver_resource_objects{service_name="kubernetes-apiserver"}))` -}}
        {{- $_ := set (first $panel.targets) "legendFormat" "{{group}}/{{resource}}" -}}
        {{- $_ := set $panel "description" "Object counts per API group and resource. The maximum across the API servers avoids counting the same objects on each server." -}}
      {{- else if eq $id 15 -}}
        {{- $_ := set $panel "title" "Kubernetes system logs" -}}
        {{- $_ := set (first $panel.targets) "expr" "\"k8s.namespace.name\":=\"kube-system\"" -}}
        {{- $_ := set (first $panel.targets) "query" (first $panel.targets).expr -}}
        {{- $_ := set $panel "description" "Logs collected from kube-system pods." -}}
      {{- end -}}
    {{- end -}}
    {{- $panels = append $panels $panel -}}
  {{- end -}}
  {{- $_ := set $dashboard "panels" $panels -}}
  {{- if has $file (list "valkey-managed.json" "postgresql-managed.json" "kubernetes-control-plane.json") -}}
    {{- $_ := set $dashboard "tags" (append (without $dashboard.tags "timeweb") "k0s") -}}
    {{- $_ := set $dashboard "description" (printf "%s on k0s" $dashboard.title) -}}
  {{- end -}}
  {{- $_ := set $result $file (mustToJson $dashboard) -}}
{{- end -}}
{{- toYaml $result -}}
{{- end -}}
