from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import pytest

import grounded.telemetry as telemetry
from grounded.api import StrictJSONRoute
from grounded.request_ids import RequestIDMiddleware


def make_test_app(exporter: InMemorySpanExporter | None = None, metric_reader: InMemoryMetricReader | None = None) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    app.router.route_class = StrictJSONRoute
    telemetry.configure_telemetry(app, exporter=exporter, metric_reader=metric_reader)

    @app.get("/private/{customer_id}")
    def private(customer_id: str) -> dict[str, str]:
        return {"result": "ok"}

    @app.get("/failure")
    def failure() -> None:
        raise HTTPException(status_code=422, detail="private error detail")

    return app


def test_request_span_uses_route_template_and_excludes_request_content() -> None:
    exporter = InMemorySpanExporter()
    app = make_test_app(exporter)
    with TestClient(app) as client:
        response = client.get(
            "/private/customer-secret?email=person%40example.com",
            headers={
                "x-request-id": "request.safe-123",
                "authorization": "Bearer private-token",
                "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
                "baggage": "customer.name=private-name",
            },
        )
        assert response.status_code == 200

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "HTTP GET /private/{customer_id}"
    assert span.attributes["http.route"] == "/private/{customer_id}"
    assert span.attributes["http.request.method"] == "GET"
    assert span.attributes["http.response.status_code"] == 200
    assert span.attributes["grounded.request_id"] == "request.safe-123"
    assert span.context.trace_id == int("4bf92f3577b34da6a3ce929d0e0e4736", 16)
    rendered = repr(span.attributes)
    for private_value in ("customer-secret", "person@example.com", "private-token", "private-name"):
        assert private_value not in rendered


def test_error_span_records_status_without_exception_content() -> None:
    exporter = InMemorySpanExporter()
    app = make_test_app(exporter)
    with TestClient(app) as client:
        response = client.get("/failure")
        assert response.status_code == 422

    span = exporter.get_finished_spans()[0]
    assert span.attributes["http.response.status_code"] == 422
    assert not span.events


def test_tracing_is_disabled_without_explicit_exporter_or_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_METRICS_EXPORTER", raising=False)
    assert telemetry.configure_telemetry(FastAPI()) is None


def test_tracing_respects_standard_export_disable_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    assert telemetry.configure_telemetry(FastAPI()) is None


def test_tracing_rejects_invalid_sampling_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "1.5")
    with pytest.raises(RuntimeError, match="between 0 and 1"):
        telemetry.configure_telemetry(FastAPI(), exporter=InMemorySpanExporter())


def test_tracing_rejects_non_numeric_sampling_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "all")
    with pytest.raises(RuntimeError, match="must be a number"):
        telemetry.configure_telemetry(FastAPI(), exporter=InMemorySpanExporter())


def test_metrics_are_opt_in_and_exclude_request_content() -> None:
    reader = InMemoryMetricReader()
    app = make_test_app(metric_reader=reader)
    with TestClient(app) as client:
        response = client.get(
            "/private/customer-secret?email=person%40example.com",
            headers={"x-request-id": "request.safe-123", "authorization": "Bearer private-token"},
        )
        assert response.status_code == 200
        data = reader.get_metrics_data()

    assert data is not None
    metrics = {
        metric.name: metric
        for resource_metrics in data.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
    }
    count = metrics["grounded.http.server.requests"].data.data_points[0]
    duration = metrics["grounded.http.server.request.duration"].data.data_points[0]
    assert count.value == 1
    assert duration.count == 1
    assert duration.sum > 0
    assert count.attributes == {
        "http.request.method": "GET",
        "http.route": "/private/{customer_id}",
        "http.response.status_code": 200,
    }
    rendered = repr((count.attributes, duration.attributes))
    for private_value in ("customer-secret", "person@example.com", "private-token", "request.safe-123"):
        assert private_value not in rendered
