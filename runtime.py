"""Production runtime wiring ADK Runner, persistent sessions, Cloud Trace, and FastAPI server."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException
from google.adk.runners import Runner
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field

from support_desk_agent.agent import app as adk_app_definition
from support_desk_agent.config import Settings, get_settings
from support_desk_agent.memory import (
    build_memory_service,
    build_session_service,
    consolidate_session_memory,
)
from support_desk_agent.observability import configure_observability, get_logger, get_tracer
from support_desk_agent.security import PiiRedactor


class ChatTurnRequest(BaseModel):
    """Strict input contract for the HTTP support desk endpoint."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(..., min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)


class ChatTurnResponse(BaseModel):
    """Structured HTTP response returning session tracking and agent reply."""

    session_id: str
    response_text: str
    pending_confirmations: list[dict[str, Any]] = Field(default_factory=list)


def build_runner(settings: Settings | None = None) -> tuple[Runner, Any, Any]:
    """Create a persistent ADK Runner wired with session storage and optional Memory Bank."""
    cfg = settings or get_settings()
    configure_observability(cfg)
    session_service = build_session_service(cfg)
    memory_service = build_memory_service(cfg)
    runner = Runner(
        app=adk_app_definition,
        session_service=session_service,
        memory_service=memory_service,
    )
    return runner, session_service, memory_service


def build_vertex_agent_engine_app() -> Any:
    """Wrap the ADK App for Vertex AI Agent Engine deployment with Cloud Trace enabled."""
    from vertexai.agent_engines import AdkApp

    return AdkApp(app=adk_app_definition, enable_tracing=True)


def create_fastapi_app(settings: Settings | None = None) -> FastAPI:
    """Create the authenticated Cloud Run FastAPI service wrapping the ADK Runner."""
    cfg = settings or get_settings()
    configure_observability(cfg)
    logger = get_logger("support_desk.runtime")
    tracer = get_tracer("support_desk.runtime")
    redactor = PiiRedactor(
        project_id=cfg.project_id,
        enable_cloud_dlp=cfg.enable_cloud_dlp,
    )
    runner, session_service, memory_service = build_runner(cfg)

    api = FastAPI(
        title="Northstar Enterprise Support Desk Agent",
        version="0.1.0",
    )

    @api.get("/healthz")
    async def healthcheck() -> dict[str, str]:
        return {"status": "ok", "app": cfg.app_name}

    @api.post("/v1/chat", response_model=ChatTurnResponse)
    async def invoke_chat(
        request: ChatTurnRequest,
        background_tasks: BackgroundTasks,
    ) -> ChatTurnResponse:
        session_id = request.session_id or f"sess-{uuid.uuid4().hex[:12]}"
        with tracer.start_as_current_span("http.invoke_chat") as span:
            span.set_attribute("support_desk.session_id", session_id)
            span.set_attribute("support_desk.user_id", request.user_id)
            try:
                existing = await session_service.get_session(
                    app_name=cfg.app_name,
                    user_id=request.user_id,
                    session_id=session_id,
                )
                if existing is None:
                    await session_service.create_session(
                        app_name=cfg.app_name,
                        user_id=request.user_id,
                        session_id=session_id,
                    )

                content = types.Content(
                    role="user",
                    parts=[types.Part(text=request.message)],
                )
                reply_chunks: list[str] = []
                pending_confirmations: list[dict[str, Any]] = []

                async for event in runner.run_async(
                    user_id=request.user_id,
                    session_id=session_id,
                    new_message=content,
                ):
                    actions = getattr(event, "actions", None)
                    requested = getattr(actions, "requested_tool_confirmations", None) or {}
                    for call_id, confirmation in requested.items():
                        pending_confirmations.append(
                            {
                                "function_call_id": call_id,
                                "hint": getattr(confirmation, "hint", ""),
                                "payload": getattr(confirmation, "payload", None),
                            }
                        )
                    if event.is_final_response() and event.content and event.content.parts:
                        for part in event.content.parts:
                            if getattr(part, "text", None):
                                reply_chunks.append(part.text)

                if memory_service is not None:
                    updated_session = await session_service.get_session(
                        app_name=cfg.app_name,
                        user_id=request.user_id,
                        session_id=session_id,
                    )
                    if updated_session is not None:
                        background_tasks.add_task(
                            consolidate_session_memory,
                            memory_service,
                            updated_session,
                            redactor=redactor,
                        )

                response_text = "\n".join(reply_chunks).strip()
                logger.info(
                    "chat_turn_completed",
                    session_id=session_id,
                    pending_confirmation_count=len(pending_confirmations),
                )
                return ChatTurnResponse(
                    session_id=session_id,
                    response_text=response_text,
                    pending_confirmations=pending_confirmations,
                )
            except Exception as exc:
                logger.error(
                    "chat_turn_failed",
                    session_id=session_id,
                    error_type=type(exc).__name__,
                )
                raise HTTPException(
                    status_code=500,
                    detail="Support desk invocation failed; check structured logs.",
                ) from exc

    return api
