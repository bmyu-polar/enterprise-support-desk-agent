"""Custom ADK BasePlugin enforcing guardrails, PII redaction, intent/outcome logs, tracing, and async memory."""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry.trace import Status, StatusCode

from support_desk_agent.config import Settings, get_settings
from support_desk_agent.memory import schedule_async_memory_consolidation
from support_desk_agent.observability import get_logger, get_tracer
from support_desk_agent.security import (
    PiiRedactor,
    sanitize_with_model_armor,
    validate_tool_policy,
)


class GuardrailAndTelemetryPlugin(BasePlugin):
    """App-wide ADK plugin enforcing security guardrails, structured observability, and async memory.

    Responsibilities wired into every invocation:
    1. ``before_model_callback``: Blocks prompt injection via local rules + optional Model Armor
       and scrubs PII from user messages before model dispatch.
    2. ``before_tool_callback``: Enforces tool allowlist and refund hard caps, logs correlated
       execution *intent* in structured JSON, and opens an OpenTelemetry span.
    3. ``after_tool_callback`` / ``on_tool_error_callback``: Logs correlated execution *outcome*
       with latency, closes the OpenTelemetry span, and converts unexpected errors into guided
       recovery dictionaries.
    4. ``after_agent_callback``: Schedules off-path async memory consolidation after PII scrubbing.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        name: str = "guardrail_and_telemetry_plugin",
    ) -> None:
        super().__init__(name=name)
        self._settings = settings or get_settings()
        self._redactor = PiiRedactor(
            project_id=self._settings.project_id,
            enable_cloud_dlp=self._settings.enable_cloud_dlp,
        )
        self._logger = get_logger("support_desk.plugin")
        self._tracer = get_tracer("support_desk.plugin")
        self._inflight_calls: dict[str, dict[str, Any]] = {}

    def _call_key(self, tool: BaseTool, tool_context: ToolContext) -> str:
        call_id = getattr(tool_context, "function_call_id", None)
        if call_id:
            return str(call_id)
        invocation_id = getattr(tool_context, "invocation_id", "local")
        return f"{invocation_id}:{tool.name}"

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Inspect outbound model inputs for prompt injection and scrub raw PII."""
        contents = getattr(llm_request, "contents", None) or []
        for content in contents:
            if getattr(content, "role", None) != "user":
                continue
            for part in getattr(content, "parts", None) or []:
                text = getattr(part, "text", None)
                if not isinstance(text, str) or not text:
                    continue
                verdict = sanitize_with_model_armor(text, settings=self._settings)
                if not verdict.allowed:
                    self._logger.warning(
                        "guardrail_model_blocked",
                        agent_name=getattr(callback_context, "agent_name", "unknown"),
                        rule_id=verdict.rule_id,
                        reason=verdict.reason,
                    )
                    return LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[types.Part(text=verdict.reason)],
                        )
                    )
                part.text = self._redactor.redact_text(text)
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce tool policy guardrails, emit structured intent log, and open an OTel span."""
        correlation_id = str(uuid.uuid4())
        key = self._call_key(tool, tool_context)
        session = getattr(tool_context, "session", None)
        session_id = getattr(session, "id", "unknown")
        user_id = getattr(session, "user_id", "unknown")
        agent_name = getattr(tool_context, "agent_name", "unknown")

        redacted_args = self._redactor.redact_payload(tool_args)
        span = self._tracer.start_span(f"tool.{tool.name}")
        span.set_attribute("support_desk.tool_name", tool.name)
        span.set_attribute("support_desk.correlation_id", correlation_id)
        span.set_attribute("support_desk.session_id", str(session_id))
        span.set_attribute("support_desk.agent_name", str(agent_name))

        self._inflight_calls[key] = {
            "correlation_id": correlation_id,
            "start_monotonic": time.monotonic(),
            "span": span,
            "session_id": session_id,
            "user_id": user_id,
            "agent_name": agent_name,
        }

        self._logger.info("tool_execution_intent",
            correlation_id=correlation_id,
            session_id=session_id,
            user_id=user_id,
            agent_name=agent_name,
            tool_name=tool.name,
            planned_args=redacted_args,
        )

        verdict = validate_tool_policy(tool.name, tool_args, settings=self._settings)
        if not verdict.allowed:
            elapsed_ms = round((time.monotonic() - self._inflight_calls[key]["start_monotonic"]) * 1000, 2)
            self._inflight_calls.pop(key, None)
            span.set_attribute("support_desk.status", "blocked_by_policy")
            span.set_status(Status(StatusCode.ERROR, verdict.rule_id))
            span.end()
            self._logger.warning("tool_execution_outcome",
                correlation_id=correlation_id,
                session_id=session_id,
                agent_name=agent_name,
                tool_name=tool.name,
                status="blocked_by_policy",
                rule_id=verdict.rule_id,
                latency_ms=elapsed_ms,
            )
            return {
                "status": "error",
                "error_code": verdict.rule_id.upper(),
                "error_message": verdict.reason,
                "recovery_hint": (
                    "Follow the policy guidance in error_message and do not retry the blocked "
                    "parameters."
                ),
            }

        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Emit correlated structured outcome log, close OTel span, and scrub PII from outputs."""
        del tool_args
        key = self._call_key(tool, tool_context)
        call_meta = self._inflight_calls.pop(key, None) or {}
        correlation_id = call_meta.get("correlation_id", str(uuid.uuid4()))
        start_time = call_meta.get("start_monotonic", time.monotonic())
        latency_ms = round((time.monotonic() - start_time) * 1000, 2)

        scrubbed_result = self._redactor.redact_payload(result)
        outcome_status = (
            scrubbed_result.get("status", "ok")
            if isinstance(scrubbed_result, dict)
            else "ok"
        )

        span = call_meta.get("span")
        if span is not None:
            span.set_attribute("support_desk.status", str(outcome_status))
            span.set_attribute("support_desk.latency_ms", latency_ms)
            if outcome_status == "error":
                span.set_status(Status(StatusCode.ERROR, str(scrubbed_result.get("error_code", ""))))
            else:
                span.set_status(Status(StatusCode.OK))
            span.end()

        self._logger.info("tool_execution_outcome",
            correlation_id=correlation_id,
            session_id=call_meta.get("session_id", "unknown"),
            user_id=call_meta.get("user_id", "unknown"),
            agent_name=call_meta.get("agent_name", "unknown"),
            tool_name=tool.name,
            status=outcome_status,
            latency_ms=latency_ms,
            outcome_keys=(
                sorted(scrubbed_result.keys())
                if isinstance(scrubbed_result, dict)
                else []
            ),
        )
        return scrubbed_result if isinstance(scrubbed_result, dict) else None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Record structured error outcome, finish OTel span, and return guided recovery dict."""
        del tool_args
        key = self._call_key(tool, tool_context)
        call_meta = self._inflight_calls.pop(key, None) or {}
        correlation_id = call_meta.get("correlation_id", str(uuid.uuid4()))
        start_time = call_meta.get("start_monotonic", time.monotonic())
        latency_ms = round((time.monotonic() - start_time) * 1000, 2)

        span = call_meta.get("span")
        if span is not None:
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            span.end()

        self._logger.error("tool_execution_outcome",
            correlation_id=correlation_id,
            session_id=call_meta.get("session_id", "unknown"),
            agent_name=call_meta.get("agent_name", "unknown"),
            tool_name=tool.name,
            status="error",
            error_type=type(error).__name__,
            latency_ms=latency_ms,
        )
        return {
            "status": "error",
            "error_code": "UNHANDLED_TOOL_EXCEPTION",
            "error_message": (
                f"Tool '{tool.name}' failed unexpectedly ({type(error).__name__}). "
                "Please verify the input arguments or escalate to a human specialist."
            ),
            "recovery_hint": (
                "Check all required arguments against the tool schema before retrying once."
            ),
        }

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        """Trigger non-blocking background memory consolidation after the root coordinator finishes."""
        if agent.name != "support_desk_coordinator":
            return None
        invocation_ctx = getattr(callback_context, "_invocation_context", None)
        memory_service = getattr(invocation_ctx, "memory_service", None)
        session = getattr(invocation_ctx, "session", None)
        if memory_service is not None and session is not None:
            schedule_async_memory_consolidation(
                memory_service,
                session,
                redactor=self._redactor,
            )
        return None
