{{- define "grounded-or-not.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "grounded-or-not.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "grounded-or-not.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "grounded-or-not.labels" -}}
app.kubernetes.io/name: {{ include "grounded-or-not.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "grounded-or-not.selectorLabels" -}}
app.kubernetes.io/name: {{ include "grounded-or-not.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "grounded-or-not.image" -}}
{{- if not .repository -}}{{ fail "image repository must not be empty" }}{{- end -}}
{{- if .digest -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" .digest) -}}{{ fail "image digest must use sha256:<64 lowercase hex characters>" }}{{- end -}}
{{- printf "%s@%s" .repository .digest -}}
{{- else -}}
{{- if not .tag -}}{{ fail "image tag must not be empty when digest is not set" }}{{- end -}}
{{- printf "%s:%s" .repository .tag -}}
{{- end -}}
{{- end -}}
