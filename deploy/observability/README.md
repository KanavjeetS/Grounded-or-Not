# Local observability stack

This optional stack collects API and external batch-worker OTLP metrics, probes API `/health/ready`, and provides a provisioned Prometheus data source, Grafana operations dashboard, and Prometheus alert rules. Metric attributes remain the fixed route, status, and outcome values emitted by the application; tenant, batch, policy, answer, and request identifiers are not included.

## Start

Set a unique local Grafana password, then start the existing API/dashboard and observability services:

```powershell
$env:GROUNDED_GRAFANA_PASSWORD = "replace-with-a-local-secret"
docker compose -f compose.yaml -f compose.observability.yaml up --build -d
```

Open the dashboard at `http://localhost:3000` and Prometheus at `http://localhost:9090`. Grafana is bound to loopback, anonymous access and account sign-up are disabled, and the password is supplied from the environment. Do not expose these development endpoints directly to a public network. Use the production identity provider, secret manager, TLS ingress, and managed metrics retention controls when deploying outside a developer workstation.

To export metrics from external batch workers too, enable the existing `batch-worker` profile using `--profile batch-worker`. Prometheus retains local data for 15 days. Grafana provisions the `Grounded Operations` dashboard read-only from this repository.

## Dashboard and starter alerts

The dashboard displays API readiness, request rate, 5xx ratio, p95 latency, batch item outcomes and latency, terminal batch-job states, queue claims, and worker lease events. Prometheus rules cover API readiness and Collector scrape availability, sustained API errors and latency, batch item failures, jobs completed with errors, queue-claim failures, and lost leases.

The 5% error/failure ratios, 100-request/20-item minimum windows, and two-second p95 threshold are starter values. Set service objectives and paging policy from representative workload, customer commitments, and on-call capacity before treating these alerts as production SLOs. Prometheus evaluates the rules but does not deliver pages; connect an authenticated Alertmanager or managed alerting service and document ownership and routing before production use. Alert annotations link to the [operations runbook](runbook.md), which includes safe checks and route/batch queries. Low traffic can produce insufficient samples, so the absence of an alert is not evidence that an SLO is met.
