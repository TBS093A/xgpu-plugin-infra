"""Bounded metrics and opt-in OTLP spans. Never collect request bodies or raw URLs."""

from __future__ import annotations

import logging
import os
import re
from time import perf_counter

from fastapi import FastAPI, Request, Response
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult
from opentelemetry.trace import NoOpTracer, SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

log = logging.getLogger("uvicorn.error")
propagation = TraceContextTextMapPropagator()
_SAFE_ID = re.compile(r"[a-zA-Z0-9._:-]{1,64}")


class CountingExporter(OTLPSpanExporter):
    def __init__(self, endpoint: str, failures: Counter):
        super().__init__(endpoint=endpoint, timeout=3)
        self.failures = failures

    def export(self, spans):
        result = SpanExportResult.FAILURE
        try:
            result = super().export(spans)
            return result
        finally:
            if result != SpanExportResult.SUCCESS:
                self.failures.inc()


class InfraTelemetry:
    def __init__(self):
        self.provider = None
        self.tracer = NoOpTracer()
        self.registry = CollectorRegistry()
        self.duration = Histogram(
            "xgpu_infra_operation_duration_seconds",
            "Infra handler latency",
            ["operation", "status_class"],
            registry=self.registry,
        )
        self.failures = Counter(
            "xgpu_infra_trace_export_errors_total", "Failed OTLP trace batches", registry=self.registry
        )

    def start(self):
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        if not endpoint:
            return
        self.provider = TracerProvider(
            resource=Resource({"service.name": "xgpu-infra"}), shutdown_on_exit=False
        )
        self.provider.add_span_processor(
            BatchSpanProcessor(
                CountingExporter(endpoint, self.failures),
                max_queue_size=1024,
                max_export_batch_size=128,
                schedule_delay_millis=1000,
            )
        )
        self.tracer = self.provider.get_tracer("xgpu_infra")

    def shutdown(self):
        if self.provider:
            self.provider.shutdown()
            self.provider = None
            self.tracer = NoOpTracer()

    def install(self, app: FastAPI):
        @app.get("/metrics", include_in_schema=False)
        def metrics():
            return Response(generate_latest(self.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

        @app.middleware("http")
        async def observe(request: Request, call_next):
            path = request.url.path
            if path != "/operations/execute" and not path.startswith("/capabilities/"):
                return await call_next(request)
            started = perf_counter()
            status = 500
            with self.tracer.start_as_current_span(
                "infra.request",
                context=propagation.extract(request.headers),
                kind=SpanKind.SERVER,
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                try:
                    response = await call_next(request)
                    status = response.status_code
                    propagation.inject(response.headers)
                    return response
                finally:
                    operation = getattr(request.state, "infra_operation", "unknown")
                    self.duration.labels(operation, f"{status // 100}xx").observe(perf_counter() - started)
                    span.update_name(operation)
                    span.set_attribute("http.response.status_code", status)
                    if status >= 400:
                        span.set_status(StatusCode.ERROR)
                    project = getattr(request.state, "infra_project", None)
                    if project is not None:
                        span.set_attribute("xgpu.project_id", project)
                    ids = {
                        "request_id": request.headers.get("x-request-id", ""),
                        "operation_id": getattr(request.state, "infra_id", ""),
                    }
                    for key, value in ids.items():
                        if _SAFE_ID.fullmatch(value):
                            span.set_attribute("xgpu." + key, value)
                    ctx = span.get_span_context()
                    if ctx.is_valid:
                        log.info(
                            "infra operation=%s status=%s trace_id=%032x span_id=%016x",
                            operation,
                            status,
                            ctx.trace_id,
                            ctx.span_id,
                        )
