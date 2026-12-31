{{- define "core-platform.clusterPipelineDashboard" -}}
{{- $dashboard := . -}}
{{- $metrics := dict "type" "victoriametrics-metrics-datasource" "uid" "victoriametrics" -}}
{{- $signals := list "metric_points" "log_records" "spans" -}}
{{- $names := list "Metrics" "Logs" "Traces" -}}
{{- $refs := list "A" "B" "C" -}}
{{- $exporters := `collector!="",collector=~"${collector:regex}",exporter=~"${exporter:regex}"` -}}
{{- range $var := $dashboard.templating.list -}}
  {{- $query := replace "app_kubernetes_io_name" "collector" $var.query -}}
  {{- if eq $var.name "collector" -}}
    {{- $query = `label_values(up{collector!=""}, collector)` -}}
  {{- end -}}
  {{- $_ := set $var "query" $query -}}
  {{- $_ := set $var "definition" $query -}}
{{- end -}}
{{- range $panel := $dashboard.panels -}}
  {{- if ge (int $panel.gridPos.y) 40 -}}
    {{- $_ := set $panel.gridPos "y" (add $panel.gridPos.y 4) -}}
  {{- end -}}
  {{- range $q := $panel.targets -}}
    {{- if contains "otelcol_" $q.expr -}}
      {{- $_ := set $q "expr" (replace "app_kubernetes_io_name" "collector" $q.expr) -}}
    {{- end -}}
  {{- end -}}
  {{- $id := int $panel.id -}}
  {{- if eq $id 4 -}}
    {{- $_ := set (first $panel.targets) "legendFormat" "{{host}}" -}}
  {{- else if eq $id 5 -}}
    {{- $_ := set (first $panel.targets) "expr" `process_resident_memory_bytes{service_name="victoriatraces"}` -}}
  {{- else if eq $id 9 -}}
    {{- range $idx, $q := $panel.targets -}}
      {{- $signal := index $signals $idx -}}
      {{- $failed := printf "sum by (collector, exporter) (rate(otelcol_exporter_send_failed_%s_total{%s}[5m]))" $signal $exporters -}}
      {{- $sent := printf "sum by (collector, exporter) (rate(otelcol_exporter_sent_%s_total{%s}[5m]))" $signal $exporters -}}
      {{- $_ := set $q "expr" (printf "%s or (0 * %s)" $failed $sent) -}}
      {{- $_ := set $q "legendFormat" (printf "%s / {{exporter}} ({{collector}})" (index $names $idx)) -}}
    {{- end -}}
    {{- $_ := set $panel "description" "A reporting exporter with no failure series is shown at zero. Exporter activity distinguishes idle pipelines from missing measurements." -}}
  {{- else if eq $id 17 -}}
    {{- $_ := set $panel "targets" (list
        (dict "refId" "A" "expr" `process_resident_memory_bytes{service_name=~"alertmanager|victoriatraces"}` "legendFormat" "{{service_name}}")
        (dict "refId" "B" "expr" `otelcol_process_memory_rss{collector!="",collector=~"${collector:regex}"}` "legendFormat" "{{collector}} {{service_instance_id}}")) -}}
  {{- else if eq $id 18 -}}
    {{- $_ := set $panel "targets" (list
        (dict "refId" "A" "expr" `rate(process_cpu_seconds_total{service_name=~"alertmanager|victoriatraces"}[5m])` "legendFormat" "{{service_name}}")
        (dict "refId" "B" "expr" `rate(otelcol_process_cpu_seconds_total{collector!="",collector=~"${collector:regex}"}[5m])` "legendFormat" "{{collector}} {{service_instance_id}}")) -}}
  {{- end -}}
{{- end -}}
{{- $targets := list -}}
{{- range $idx, $signal := $signals -}}
  {{- $expr := printf "(sum(rate({__name__=~\"otelcol_exporter_(sent|send_failed)_%s_total\",%s}[5m])) > bool 0) or on() vector(-1)" $signal $exporters -}}
  {{- $targets = append $targets (dict "refId" (index $refs $idx) "expr" $expr "legendFormat" (index $names $idx) "instant" true "range" false) -}}
{{- end -}}
{{- $mapping := dict "type" "value" "options" (dict
    "-1" (dict "text" "Metrics unavailable" "color" "orange")
    "0" (dict "text" "No traffic" "color" "gray")
    "1" (dict "text" "Traffic observed" "color" "green")) -}}
{{- $fields := dict "defaults" (dict "mappings" (list $mapping)) "overrides" (list) -}}
{{- $options := dict "graphMode" "none" "colorMode" "value" "textMode" "value_and_name" "reduceOptions" (dict "calcs" (list "lastNotNull") "values" false) -}}
{{- $activity := dict "id" 20 "title" "OpenTelemetry exporter activity"
    "description" "Successful and failed exports in the last five minutes for the selected collectors and exporters."
    "type" "stat" "gridPos" (dict "x" 0 "y" 40 "w" 24 "h" 4) "datasource" $metrics
    "fieldConfig" $fields "options" $options "targets" $targets -}}
{{- $_ := set $dashboard "panels" (append $dashboard.panels $activity) -}}
{{- end -}}
