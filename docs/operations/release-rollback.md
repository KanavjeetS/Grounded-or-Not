# Helm deployment and rollback runbook

This runbook covers application releases installed with `deploy/helm/grounded-or-not`. It does not replace database backup, point-in-time recovery, or failover procedures. Use the matching [PostgreSQL operations guide](postgres-policy-store.md), [batch guide](postgres-batch.md), or [impact-review guide](postgres-impact-reviews.md) for state recovery.

## Before deploying

1. Record the source commit, chart version, API and dashboard image digests, operator, and change window. Use immutable image digests in the protected values file. Do not put credentials in Helm values or source control; reference Kubernetes Secrets.
2. Check the current Helm revision and workload state. Keep the deployment record and any rendered manifests in access-controlled storage because configuration can reveal infrastructure details:

   ```sh
   helm history grounded --namespace grounded
   helm status grounded --namespace grounded
   helm get values grounded --namespace grounded --all
   ```

3. Confirm that each configured database has a recent, restorable backup and that its migration is compatible with both the new and previous application versions. Helm rollback changes Kubernetes resources; it does not undo a completed database migration or restore database contents.
4. Check the planned image and chart against the release evidence in [releasing.md](../releasing.md). Do not route customer traffic to a build whose source, artifact provenance, and security checks are unknown.

## Deploy

The chart defaults to one API replica with a `Recreate` strategy because the filesystem policy store is single-writer. Expect a brief API interruption during that deployment. Multiple replicas require the shared-storage or PostgreSQL configuration documented in the [chart guide](../../deploy/helm/grounded-or-not/README.md).

With the release's pinned API and dashboard digests set in `site-values.yaml`:

```sh
helm upgrade --install grounded ./deploy/helm/grounded-or-not \
  --namespace grounded --create-namespace \
  --values site-values.yaml \
  --atomic --wait --timeout 15m
```

`--atomic` asks Helm to roll back a failed Kubernetes upgrade. Database migration hooks are separate state changes; a successful migration is not reversed by that rollback.

For the default release name and chart name, check the API and dashboard rollouts:

```sh
kubectl rollout status deployment/grounded-grounded-or-not-api \
  --namespace grounded --timeout 10m
kubectl rollout status deployment/grounded-grounded-or-not-dashboard \
  --namespace grounded --timeout 10m
kubectl get pods --namespace grounded \
  --selector app.kubernetes.io/instance=grounded
```

If `fullnameOverride` or the Helm release name differs, use the rendered deployment names. Verify `/health/live` and `/health/ready` from an authorized network path, confirm the dashboard loads, and check the organization's monitoring for API errors, latency, batch failures, and worker lease events. Readiness confirms runtime contract checks; it does not establish verifier quality or production qualification. Use synthetic smoke requests and do not include customer answers or policies in deployment annotations or telemetry.

## Roll back an application release

If the upgrade completed but the release causes an incident, identify the last known good Helm revision and restore it:

```sh
helm history grounded --namespace grounded
helm rollback grounded <last-known-good-revision> \
  --namespace grounded --wait --timeout 15m
```

For a failed upgrade with `--atomic`, inspect `helm status` and `helm history` first; Helm may already have restored the previous revision. Preserve the failed rollout's events and logs for diagnosis. Do not uninstall the release or delete persistent volume claims as a rollback method.

If no previous Helm revision exists, redeploy the last verified chart and values file with the previously recorded image digests. Confirm the release's image references with `helm get manifest` and the running pod specifications before sending traffic.

After rollback, verify both deployments are available, `/health/ready` returns HTTP 200, and synthetic verification reaches the expected API response. Observe at least two alert evaluation windows and reconcile any in-flight batch jobs through the authenticated batch API. Follow [the alert triage runbook](../../deploy/observability/runbook.md) and record the failed and restored revisions, image digests, impact window, checks, and remaining actions.

## Database and policy data incidents

Do not use Helm rollback to recover a database or policy store. Do not drop or overwrite a populated database, delete a policy-store volume, or restore an old filesystem snapshot over the live store. First identify the affected backend and preserve the current state. Restore a database-native backup to an isolated recovery target, validate it using the applicable database guide, and plan a controlled cutover. For signed policy history, verify the backup, publication signatures, and event chain before restoring; the API's PostgreSQL restore path only imports into an empty tenant store.

Record incident details without customer answer text, policy text, access tokens, or secret values. Deployment recovery is not evidence that SLOs are met; alert thresholds, routing, ownership, and sustained-load evidence must be established for the production workload.
