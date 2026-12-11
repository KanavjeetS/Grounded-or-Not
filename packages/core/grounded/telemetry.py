"""Opt-in OpenTelemetry tracing without recording request contents."""

from __future__ import annotations

import os
from typing import Any

def configure_tracing(app: Any, *, exporter: Any | None = None) -> Any | None:
    """Configure OTLP tracing only when explicitly enabled by an endpoint.

    An injected exporter is intended for deterministic tests. Production exports use
    the standard OTEL_EXPORTER_OTLP_* environment variables.
    """
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    exporter_name = os.environ.get("OTEL_TRACES_EXPORTER", "otlp").lower()
    if exporter is None and (not endpoint or exporter_name == "none"):
        return None
    if exporter is None and exporter_name != "otlp":
        raise RuntimeError("OTEL_TRACES_EXPORTER must be 'otlp' or 'none'.")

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
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError as error:
        raise RuntimeError("Install the 'server' extra to enable OpenTelemetry tracing.") from error

    service_name = os.environ.get("OTEL_SERVICE_NAME", "grounded-api")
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
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}), sampler=samplers[sampler_name]
    )
    active_exporter = exporter if exporter is not None else OTLPSpanExporter()
    processor = SimpleSpanProcessor(active_exporter) if exporter is not None else BatchSpanProcessor(active_exporter)
    provider.add_span_processor(processor)
    app.state.grounded_tracer = provider.get_tracer("grounded.api", "0.1.0")
    app.state.grounded_trace_provider = provider
    app.router.on_shutdown.append(provider.shutdown)
    return provider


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
