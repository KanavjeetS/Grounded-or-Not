# Grounded or Not observability runbook

Use this guide with the `Grounded Operations` dashboard and the alert rules in `alerts.yaml`. The initial thresholds are examples, not approved service-level objectives. Check the alert's sample volume and current release before changing policy state or replaying customer work.

## Safe first checks

1. In Prometheus, open **Status → Targets**. Confirm `grounded-otel-collector` and `grounded-api-readiness` are up. The readiness probe uses the API's public `/health/ready` endpoint and expects HTTP 200.
2. In Grafana, open **Grounded Operations** and set the range to the alert window. Check API readiness, request rate, 5xx ratio, route latency, batch outcomes, and worker signals together.
3. Check the API, worker, and Collector container logs for exception classes and component state. Application logs intentionally omit exception text and request content; use request IDs from authorized caller records if a specific request needs investigation.
4. Confirm whether a deployment, schema/image change, storage event, or workload spike overlaps the alert. Follow the deployment's rollback procedure when impact is broad or still growing.
5. Record start/end time, affected routes or job type, sample volume, mitigation, and recovery evidence in the incident system. Do not record customer answer or policy text in observability annotations.

## Collector scrape missing

Confirm the Collector is running, its `/metrics` listener is reachable on the internal network, and Prometheus can resolve `otel-collector:9464`. Check the Collector startup configuration and logs. If API readiness is green but all application metric series disappear, inspect OTLP receiver connectivity, API `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_METRICS_EXPORTER`, and the Collector metric pipeline. A healthy Collector target alone does not prove that application metrics are arriving.

## Readiness probe missing

Check whether `blackbox-exporter` is running and can reach `http://api:18091/health/ready` from the internal Compose network. A failed scrape (`up == 0`) indicates a Prometheus-to-exporter/configuration issue; it is distinct from a failed probe where the exporter returned `probe_success == 0`.

## API not ready

Use the dashboard Operations panel or call `/health/ready` directly from an authorized local network. A 503 includes required contract check statuses; use those reasons to investigate packaged request/report schemas and startup state. If the API process is unavailable, check container health, recent release changes, memory pressure, and policy-store mount permissions. Keep readiness separate from verifier quality: `production_ready` remains false until independent quality and release gates pass.

## API server error ratio

Break the aggregate down by route and status:

```promql
sum by (http_route, http_response_status_code) (
  rate(grounded_http_server_requests_total[5m])
)
```

Check whether errors are isolated to one route or coincide with storage, dependency, or rollout changes. Use application request IDs for caller-side correlation; do not enable request-body logging to diagnose the incident. The starter alert requires at least 100 requests in five minutes.

## API latency

Inspect latency by route and confirm there is sufficient traffic for a useful quantile:

```promql
histogram_quantile(0.95,
  sum by (le, http_route) (
    rate(grounded_http_server_request_duration_seconds_bucket[10m])
  )
)
```

Compare the alert interval with request rate, rollout timing, CPU/memory limits, and dependency health. The two-second threshold is a starter value; it is not the PRD's reference-tier target and must be calibrated on the declared production hardware and workload.

## Batch item failure ratio

Break down outcomes and item latency:

```promql
sum by (grounded_batch_item_outcome) (
  rate(grounded_batch_items_processed_total[10m])
)
```

Use authenticated tenant-scoped batch APIs to identify affected job records. Check the item's returned safe failure category, input validation, storage health, and verifier availability. The metrics intentionally contain no batch IDs, tenant IDs, or answer text.

## Batch job completed with errors

Find affected jobs through authorized batch APIs or the database's tenant-scoped access path, then inspect per-item states and retry only failed, idempotent work. Verify the worker and API versions match. The metric only indicates that at least one job reached `completed_with_errors`; it is not a per-tenant count.

## Batch worker lease lost

Check PostgreSQL availability, connectivity from the worker role, lease renewal timing, and worker restarts. Confirm only one current owner writes a job and that stale writes are rejected. Let lease recovery reassign expired work; use the batch API and runbook rather than manually editing ownership rows.

## Batch worker claim errors

Check worker-to-PostgreSQL connectivity, worker-role grants, schema migration version, and database saturation. Compare claim errors with empty polls: empty means no work was available, while errors indicate unsuccessful queue access. Check that API replicas use external-worker mode when independent worker replicas are enabled.

## Recovery and closure

Resolve or roll back the underlying cause, confirm `/health/ready` returns 200, and observe metrics for at least two alert evaluation windows. Confirm batches reach terminal states and no stale worker owns active work. Capture evidence in the incident record, then review whether thresholds, routing, and the runbook need updates before the next release.
