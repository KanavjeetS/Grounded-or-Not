"""Opt-in OpenTelemetry tracing without recording request contents."""

from __future__ import annotations

import os
from contextlib import contextmanager
from collections.abc import Iterator
from typing import Any

def configure_telemetry(app: Any, *, exporter: Any | None = None, metric_reader: Any | None = None) -> Any | None:
    """Configure OTLP traces and metrics only when explicitly enabled by an endpoint.

    Injected exporters/readers are intended for deterministic tests. Production
    exports use the standard OTEL_EXPORTER_OTLP_* environment variables. Traces are
    enabled by default when an endpoint is set; metrics require OTEL_METRICS_EXPORTER=otlp.
    """
    generic_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    traces_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or generic_endpoint
    metrics_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT") or generic_endpoint
    exporter_name = os.environ.get("OTEL_TRACES_EXPORTER", "otlp").lower()
    metrics_name = os.environ.get("OTEL_METRICS_EXPORTER", "none").lower()
    traces_enabled = exporter is not None or (bool(traces_endpoint) and exporter_name == "otlp")
    metrics_enabled = metric_reader is not None or (bool(metrics_endpoint) and metrics_name == "otlp")
    if not traces_enabled and not metrics_enabled:
        return None
    if traces_enabled and exporter is None and exporter_name != "otlp":
        raise RuntimeError("OTEL_TRACES_EXPORTER must be 'otlp' or 'none'.")
    if metrics_enabled and metric_reader is None and metrics_name != "otlp":
        raise RuntimeError("OTEL_METRICS_EXPORTER must be 'otlp' or 'none'.")

    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.sampling import (
            ALWAYS_OFF,
            ALWAYS_ON,
            ParentBased,
            TraceIdRatioBased,
        )
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError as error:
        raise RuntimeError("Install the 'server' extra to enable OpenTelemetry telemetry.") from error

    resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "grounded-api")})
    trace_provider = None
    metric_provider = None
    if traces_enabled:
        try:
            sampler_arg = float(os.environ.get("OTEL_TRACES_SAMPLER_ARG", "1.0"))
        except ValueError as error:
            raise RuntimeError("OTEL_TRACES_SAMPLER_ARG must be a number between 0 and 1.") from error
        if not 0 <= sampler_arg <= 1:
            raise RuntimeError("OTEL_TRACES_SAMPLER_ARG must be between 0 and 1.")
        sampler_name = os.environ.get("OTEL_TRACES_SAMPLER", "parentbased_always_on").lower()
        root_sampler = TraceIdRatioBased(sampler_arg)
        samplers = {
            "always_on": ALWAYS_ON,
            "always_off": ALWAYS_OFF,
            "traceidratio": root_sampler,
            "parentbased_always_on": ParentBased(ALWAYS_ON),
            "parentbased_always_off": ParentBased(ALWAYS_OFF),
            "parentbased_traceidratio": ParentBased(root=root_sampler),
        }
        if sampler_name not in samplers:
            raise RuntimeError(f"Unsupported OTEL_TRACES_SAMPLER value: {sampler_name}")
        trace_provider = TracerProvider(resource=resource, sampler=samplers[sampler_name])
        active_exporter = exporter if exporter is not None else OTLPSpanExporter()
        processor = SimpleSpanProcessor(active_exporter) if exporter is not None else BatchSpanProcessor(active_exporter)
        trace_provider.add_span_processor(processor)
        app.state.grounded_tracer = trace_provider.get_tracer("grounded.api", "0.1.0")
        app.state.grounded_trace_provider = trace_provider
        app.router.on_shutdown.append(trace_provider.shutdown)
    if metrics_enabled:
        active_reader = metric_reader if metric_reader is not None else PeriodicExportingMetricReader(OTLPMetricExporter())
        metric_provider = MeterProvider(resource=resource, metric_readers=[active_reader])
        meter = metric_provider.get_meter("grounded.api", "0.1.0")
        app.state.grounded_request_counter = meter.create_counter(
            "grounded.http.server.requests", unit="{request}", description="Completed API route requests."
        )
        app.state.grounded_request_duration = meter.create_histogram(
            "grounded.http.server.request.duration", unit="s", description="API route request duration."
        )
        app.state.grounded_batch_item_counter = meter.create_counter(
            "grounded.batch.items.processed", unit="{item}", description="Batch items processed by outcome."
        )
        app.state.grounded_batch_item_duration = meter.create_histogram(
            "grounded.batch.items.duration", unit="s", description="Batch item processing duration."
        )
        app.state.grounded_batch_job_counter = meter.create_counter(
            "grounded.batch.jobs.completed", unit="{job}", description="Batch jobs reaching a terminal state."
        )
        app.state.grounded_batch_lease_counter = meter.create_counter(
            "grounded.batch.worker.lease.events", unit="{event}", description="Batch worker lease events."
        )
        app.state.grounded_batch_claim_counter = meter.create_counter(
            "grounded.batch.worker.claims", unit="{claim}", description="External batch worker queue claim outcomes."
        )
        app.state.grounded_metric_provider = metric_provider
        app.router.on_shutdown.append(metric_provider.shutdown)
    return trace_provider or metric_provider


def start_request_span(
    tracer: Any | None,
    method: str,
    route: str,
    request_id: str | None,
    traceparent: str | None = None,
) -> tuple[Any | None, Any | None]:
    """Start a low-cardinality span using only method, route template, and request ID."""
    if tracer is None:
        return None, None

    from opentelemetry import context, propagate, trace

    # Accept W3C trace context only; baggage is intentionally not propagated.
    parent = propagate.extract({"traceparent": traceparent} if traceparent else {})
    span = tracer.start_span(
        f"HTTP {method} {route}",
        context=parent,
        attributes={
            "http.request.method": method,
            "http.route": route,
            **({"grounded.request_id": request_id} if request_id else {}),
        },
    )
    token = context.attach(trace.set_span_in_context(span))
    return span, token


@contextmanager
def pipeline_stage(name: str, attributes: dict[str, str | int | float | bool] | None = None) -> Iterator[Any | None]:
    """Record a low-cardinality child span without capturing errors or request data."""
    try:
        from opentelemetry import trace
    except ImportError:
        yield None
        return

    tracer = trace.get_tracer("grounded.pipeline", "0.1.0")
    with tracer.start_as_current_span(
        name,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        yield span


def end_request_span(span: Any | None, token: Any | None, status_code: int | None) -> None:
    """End a span while recording only its numeric response status."""
    if span is None:
        return
    from opentelemetry import context
    from opentelemetry.trace import Status, StatusCode

    if status_code is not None:
        span.set_attribute("http.response.status_code", status_code)
        if status_code >= 500:
            span.set_status(Status(StatusCode.ERROR))
    try:
        span.end()
    finally:
        if token is not None:
            context.detach(token)


def record_http_metrics(
    counter: Any | None,
    duration_histogram: Any | None,
    method: str,
    route: str,
    status_code: int | None,
    duration_seconds: float,
) -> None:
    """Record a request count and duration using low-cardinality route attributes."""
    if counter is None or duration_histogram is None or status_code is None:
        return
    attributes = {
        "http.request.method": method,
        "http.route": route,
        "http.response.status_code": status_code,
    }
    counter.add(1, attributes)
    duration_histogram.record(duration_seconds, attributes)


def record_batch_item_metrics(
    counter: Any | None,
    duration_histogram: Any | None,
    outcome: str,
    duration_seconds: float,
) -> None:
    """Record a batch item using one of a fixed set of safe outcome labels."""
    if outcome not in {"processed", "rejected", "failed"} or counter is None or duration_histogram is None:
        return
    attributes = {"grounded.batch.item.outcome": outcome}
    counter.add(1, attributes)
    duration_histogram.record(duration_seconds, attributes)


def record_batch_job_metric(counter: Any | None, status: str) -> None:
    """Record a terminal batch status with bounded cardinality."""
    if status not in {"succeeded", "completed_with_errors", "cancelled"} or counter is None:
        return
    counter.add(1, {"grounded.batch.job.status": status})


def record_batch_lease_metric(counter: Any | None, outcome: str) -> None:
    """Record lease events without worker, tenant, or batch identifiers."""
    if outcome not in {"renewed", "lost", "error"} or counter is None:
        return
    counter.add(1, {"grounded.batch.lease.outcome": outcome})


def record_batch_claim_metric(counter: Any | None, outcome: str) -> None:
    """Record external-worker poll outcomes using a fixed label set."""
    if outcome not in {"claimed", "empty", "error"} or counter is None:
        return
    counter.add(1, {"grounded.batch.claim.outcome": outcome})
