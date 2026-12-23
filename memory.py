"""Persistent session/memory service factories and async background memory consolidation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from google.adk.memory.base_memory_service import BaseMemoryService
from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService
from google.adk.sessions.base_session_service import BaseSessionService
from google.adk.sessions.database_session_service import DatabaseSessionService
from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

from support_desk_agent.config import Settings, get_settings
from support_desk_agent.observability import get_logger
from support_desk_agent.security import PiiRedactor

# Strong references prevent running background memory consolidation tasks from GC.
_BACKGROUND_MEMORY_TASKS: set[asyncio.Task[None]] = set()


def build_session_service(settings: Settings | None = None) -> BaseSessionService:
    """Build a persistent session store backed by Vertex AI Agent Engine or SQL database.

    Uses ``VertexAiSessionService`` when ``AGENT_ENGINE_ID`` is configured; otherwise
    uses ``DatabaseSessionService`` (Cloud SQL PostgreSQL in production or a local
    persistent SQLite database outside process memory during development).
    """
    cfg = settings or get_settings()
    if cfg.project_id and cfg.agent_engine_id:
        return VertexAiSessionService(
            project=cfg.project_id,
            location=cfg.agent_engine_location,
            agent_engine_id=cfg.agent_engine_id,
        )

    db_url = cfg.resolved_session_db_url()
    if db_url.startswith("sqlite"):
        db_file = db_url.split("///", maxsplit=1)[-1]
        if db_file and db_file != ":memory:":
            Path(db_file).parent.mkdir(parents=True, exist_ok=True)
    return DatabaseSessionService(db_url=db_url)


def build_memory_service(settings: Settings | None = None) -> BaseMemoryService | None:
    """Build Vertex AI Memory Bank when Agent Engine is configured."""
    cfg = settings or get_settings()
    if cfg.project_id and cfg.agent_engine_id:
        return VertexAiMemoryBankService(
            project=cfg.project_id,
            location=cfg.agent_engine_location,
            agent_engine_id=cfg.agent_engine_id,
        )
    return None


def redact_session_events_for_memory(session: Any, redactor: PiiRedactor) -> Any:
    """Scrub PII from session event text parts in-place before memory consolidation."""
    events = getattr(session, "events", None) or []
    for event in events:
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text:
                part.text = redactor.redact_text(text)
    return session


async def consolidate_session_memory(
    memory_service: BaseMemoryService,
    session: Any,
    *,
    redactor: PiiRedactor | None = None,
) -> None:
    """Redact PII and persist session context into long-term memory asynchronously."""
    logger = get_logger("support_desk.memory")
    cfg = get_settings()
    active_redactor = redactor or PiiRedactor(
        project_id=cfg.project_id,
        enable_cloud_dlp=cfg.enable_cloud_dlp,
    )
    session_id = getattr(session, "id", "unknown")
    try:
        scrubbed_session = redact_session_events_for_memory(session, active_redactor)
        await memory_service.add_session_to_memory(scrubbed_session)
        logger.info(
            "memory_consolidation_outcome",
            session_id=session_id,
            status="completed",
        )
    except Exception as exc:
        logger.warning(
            "memory_consolidation_outcome",
            session_id=session_id,
            status="failed",
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


def schedule_async_memory_consolidation(
    memory_service: BaseMemoryService | None,
    session: Any,
    *,
    redactor: PiiRedactor | None = None,
) -> asyncio.Task[None] | None:
    """Schedule memory consolidation off the request path via ``asyncio.create_task``.

    Returns the created task handle when an event loop and memory service are active,
    preventing UI blocking while guaranteeing exceptions are logged cleanly.
    """
    if memory_service is None or session is None:
        return None
    logger = get_logger("support_desk.memory")
    session_id = getattr(session, "id", "unknown")
    logger.info(
        "memory_consolidation_intent",
        session_id=session_id,
        mode="async_background_task",
    )
    task = asyncio.create_task(
        consolidate_session_memory(memory_service, session, redactor=redactor),
        name=f"consolidate-memory-{session_id}",
    )
    _BACKGROUND_MEMORY_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_MEMORY_TASKS.discard)
    return task
