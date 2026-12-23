"""Structured JSON logging (structlog + Cloud Logging) and OpenTelemetry Cloud Trace setup."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from support_desk_agent.config import Settings, get_settings
from support_desk_agent.security import PiiRedactor

_OBSERVABILITY_INITIALIZED = False


def _make_pii_scrubbing_processor(redactor: PiiRedactor) -> Any:
    """Create a structlog processor that actively redacts PII from every log event."""

    def _scrub_event(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        return redactor.redact_payload(event_dict)

    return _scrub_event


def _inject_trace_context(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach active OpenTelemetry trace_id and span_id to structured JSON log records."""
    span = trace.get_current_span()
    span_ctx = span.get_span_context() if span else None
    if span_ctx and span_ctx.is_valid:
        event_dict["trace_id"] = format(span_ctx.trace_id, "032x")
        event_dict["span_id"] = format(span_ctx.span_id, "016x")
    return event_dict


def configure_observability(settings: Settings | None = None) -> None:
    """Initialize structured JSON logging and OpenTelemetry distributed tracing once."""
    global _OBSERVABILITY_INITIALIZED
    if _OBSERVABILITY_INITIALIZED:
        return

    cfg = settings or get_settings()
    redactor = PiiRedactor(
        project_id=cfg.project_id,
        enable_cloud_dlp=cfg.enable_cloud_dlp,
    )

    if cfg.enable_cloud_logging and cfg.project_id:
        try:
            import google.cloud.logging as cloud_logging

            cloud_logging.Client(project=cfg.project_id).setup_logging(
                log_level=getattr(logging, cfg.log_level, logging.INFO)
            )
        except Exception:
            logging.basicConfig(
                stream=sys.stdout,
                level=getattr(logging, cfg.log_level, logging.INFO),
                format="%(message)s",
            )
    else:
        logging.basicConfig(
            stream=sys.stdout,
            level=getattr(logging, cfg.log_level, logging.INFO),
            format="%(message)s",
        )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_trace_context,
            _make_pii_scrubbing_processor(redactor),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, cfg.log_level, logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    resource = Resource.create(
        {
            "service.name": cfg.app_name,
            "service.version": "0.1.0",
        }
    )
    provider = TracerProvider(resource=resource)
    if cfg.trace_to_cloud and cfg.project_id:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            exporter = CloudTraceSpanExporter(project_id=cfg.project_id)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except Exception:
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    _OBSERVABILITY_INITIALIZED = True


def get_logger(name: str = "support_desk_agent") -> Any:
    """Return a structured JSON logger bound with component metadata."""
    configure_observability()
    return structlog.get_logger(name)


def get_tracer(name: str = "support_desk_agent") -> trace.Tracer:
    """Return an OpenTelemetry tracer backed by the configured TracerProvider."""
    configure_observability()
    return trace.get_tracer(name)
