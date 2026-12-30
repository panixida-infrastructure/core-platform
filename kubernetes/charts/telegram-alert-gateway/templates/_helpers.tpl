{{- define "gateway.database" -}}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef:
      name: telegram-alert-gateway-db
      key: password
- name: ConnectionStrings__PostgreSqlConnectionString
  value: Host=postgres-rw.postgresql.svc;Port=5432;Database=telegram_alert_gateway;Username=telegram_alert_gateway;SSL Mode=VerifyFull;Root Certificate=/etc/postgres/ca.crt
{{- end }}

{{- define "gateway.postgresCA" -}}
- name: postgres
  secret:
    secretName: telegram-alert-gateway-db
    items:
      - key: ca.crt
        path: ca.crt
{{- end }}

{{- define "gateway.security" -}}
allowPrivilegeEscalation: false
runAsNonRoot: true
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end }}
