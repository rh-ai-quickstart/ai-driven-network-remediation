{{- define "adnr-rhdp.labels" -}}
demo.redhat.com/application: ai-driven-network-remediation
app.kubernetes.io/name: adnr-rhdp
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Real AAP + Lightspeed when aap.enabled is set, or when the order selects the
AAP base (bases.aap). Default remains mock AAP / mock ServiceNow.
*/}}
{{- define "adnr-rhdp.aapEnabled" -}}
{{- if or .Values.aap.enabled (and .Values.bases .Values.bases.aap) }}true{{- end -}}
{{- end }}

{{- define "adnr-rhdp.aapUrl" -}}
{{- .Values.aap.url -}}
{{- end }}

{{/*
Fail at render time on unusable input. The FSC workload reports Argo CD render
errors as a warning in the order details.
*/}}
{{- define "adnr-rhdp.validate" -}}
{{- if .Values.multi_user }}
{{- fail "Shared (multi-user) clusters are not supported: the quickstart uses fixed namespaces and cluster-scoped RBAC. Order the Dedicated item." }}
{{- end }}
{{- if .Values.litemaas.enabled }}
{{- if not (and .Values.litemaas.apiUrl .Values.litemaas.apiKey .Values.litemaas.model) }}
{{- fail "litemaas.enabled is true but apiUrl, apiKey or model is empty." }}
{{- end }}
{{- else if not (and .Values.llm.url .Values.llm.id .Values.llm.token) }}
{{- fail "No language model configured. Order with MaaS access, or set llm.url, llm.id and llm.token." }}
{{- end }}
{{- if ne (empty .Values.ran.detectUrl) (empty .Values.ran.classifyUrl) }}
{{- fail "RAN needs both ran.detectUrl and ran.classifyUrl. Set both, or neither to deploy Network only." }}
{{- end }}
{{- if include "adnr-rhdp.aapEnabled" . }}
{{- if not (and (hasPrefix "https://" .Values.aap.url) .Values.deployer.domain) }}
{{- fail "Real AAP needs aap.url (HTTPS gateway) and deployer.domain for the Lightspeed Route." }}
{{- end }}
{{- if not (and .Values.litemaas.enabled (hasPrefix "https://" .Values.litemaas.apiUrl) .Values.litemaas.apiKey .Values.litemaas.model) }}
{{- fail "Real AAP / Lightspeed needs LiteMaaS enabled with an HTTPS apiUrl, apiKey and model." }}
{{- end }}
{{- end }}
{{- end }}
