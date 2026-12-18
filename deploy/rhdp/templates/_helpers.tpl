{{/*
Expand per-seat users for a multi-user workshop order.

RHDP workshop orders supply user.count (and optionally user.prefix) instead
of an explicit multi_user.users list. When multi_user.users is empty and
user.count is set, generate "<prefix><n>" seats (1..count) and write them
back to .Values.multi_user.users so every per-seat template sees them.

An explicit multi_user.users list, when provided, is left untouched.
*/}}
{{- define "adnr.expandUsers" -}}
{{- if and (not .Values.multi_user.users) (.Values.user.count) -}}
{{-   $users := list -}}
{{-   $prefix := .Values.user.prefix | default "user" -}}
{{-   range $i := until (int .Values.user.count) -}}
{{-     $users = append $users (dict "username" (printf "%s%d" $prefix (add1 $i))) -}}
{{-   end -}}
{{-   $_ := set .Values.multi_user "users" $users -}}
{{- end -}}
{{- end -}}

{{- define "adnr.modelNamespace" -}}
{{- printf "adnr-%s-models" .Values.guid -}}
{{- end -}}

{{- define "adnr.dashboardOAuthClients" -}}
{{- $clients := dict -}}
{{- range $component := list "frontend" "ran-frontend" -}}
{{-   $route := printf "hub-%s" $component -}}
{{-   $client := printf "%s-%s" $route $.hub -}}
{{-   if gt (len $client) 63 -}}
{{-     fail (printf "Dashboard Route label %q exceeds 63 characters; shorten the FSC guid or seat prefix." $client) -}}
{{-   end -}}
{{-   $_ := set $clients $component (dict "id" $client "host" (printf "%s.%s" $client $.domain) "secretName" (printf "%s-oauth-client" $route)) -}}
{{- end -}}
{{- toJson $clients -}}
{{- end -}}
