"""Pytest suite covering ADK tools, Pydantic validation, HITL confirmation, and telemetry plugin."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from support_desk_agent.config import Settings
from support_desk_agent.memory import (
    redact_session_events_for_memory,
    schedule_async_memory_consolidation,
)
from support_desk_agent.plugins import GuardrailAndTelemetryPlugin
from support_desk_agent.security import PiiRedactor
from support_desk_agent.store import LEDGER
from support_desk_agent.tools import (
    approve_resolution_draft,
    check_refund_eligibility,
    create_escalation_ticket,
    escalation_requires_confirmation,
    issue_customer_refund,
    lookup_customer_order,
    refund_requires_confirmation,
    search_support_policy_kb,
)


class FakeToolContext:
    """Minimal fake matching ADK ToolContext confirmation and state surface."""

    def __init__(self, *, confirmation: SimpleNamespace | None = None) -> None:
        self.state: dict = {}
        self.actions = SimpleNamespace(escalate=False)
        self.tool_confirmation = confirmation
        self.requested_confirmations: list[dict] = []
        self.function_call_id = "call-123"
        self.agent_name = "resolution_drafter_agent"
        self.session = SimpleNamespace(id="sess-test-1", user_id="user-test")

    def request_confirmation(self, *, hint: str | None = None, payload=None) -> None:
        self.requested_confirmations.append({"hint": hint, "payload": payload})


def setup_function() -> None:
    LEDGER.reset()


def test_lookup_customer_order_valid_and_guided_error() -> None:
    ctx = FakeToolContext()
    ok_res = lookup_customer_order("ORD-1001", "alex.rivera@example.com", tool_context=ctx)
    assert ok_res["status"] == "ok"
    assert ok_res["order"]["total_usd"] == 189.50
    assert ctx.state["verified_order_id"] == "ORD-1001"

    missing_res = lookup_customer_order("ORD-9999")
    assert missing_res["status"] == "error"
    assert missing_res["error_code"] == "ORDER_NOT_FOUND"
    assert "recovery_hint" in missing_res

    bad_format = lookup_customer_order("INVALID")
    assert bad_format["status"] == "error"
    assert bad_format["error_code"] == "INVALID_ORDER_LOOKUP_INPUT"


def test_refund_eligibility_tiers() -> None:
    auto = check_refund_eligibility("ORD-1002", "wrong_item")
    assert auto["approval_tier"] == "auto_approve"

    confirm = check_refund_eligibility("ORD-1001", "damaged_in_transit")
    assert confirm["approval_tier"] == "human_confirmation_required"

    finance = check_refund_eligibility("ORD-1003", "missing_parts")
    assert finance["approval_tier"] == "finance_escalation"

    expired = check_refund_eligibility("ORD-1004", "no_longer_needed")
    assert expired["eligible"] is False
    assert expired["approval_tier"] == "exception_escalation"


def test_issue_customer_refund_hitl_pause_approve_and_reject() -> None:
    assert refund_requires_confirmation("ORD-1002", 18.99, "wrong_item", "Under cap") is False
    assert refund_requires_confirmation("ORD-1001", 189.50, "damaged_in_transit", "Over $25") is True

    # 1. First invocation without confirmation pauses and requests human approval.
    pause_ctx = FakeToolContext(confirmation=None)
    paused = issue_customer_refund(
        order_id="ORD-1001",
        amount_usd=189.50,
        reason_code="damaged_in_transit",
        justification="Outer box arrived damaged per carrier delivery note.",
        tool_context=pause_ctx,
    )
    assert paused["status"] == "pending_confirmation"
    assert len(pause_ctx.requested_confirmations) == 1
    assert len(LEDGER.refunds) == 0

    # 2. Rejected confirmation cancels without mutating ledger.
    reject_ctx = FakeToolContext(confirmation=SimpleNamespace(confirmed=False))
    rejected = issue_customer_refund(
        order_id="ORD-1001",
        amount_usd=189.50,
        reason_code="damaged_in_transit",
        justification="Outer box arrived damaged per carrier delivery note.",
        tool_context=reject_ctx,
    )
    assert rejected["status"] == "cancelled_by_human"
    assert len(LEDGER.refunds) == 0

    # 3. Approved confirmation records refund with redacted justification.
    approve_ctx = FakeToolContext(confirmation=SimpleNamespace(confirmed=True))
    approved = issue_customer_refund(
        order_id="ORD-1001",
        amount_usd=189.50,
        reason_code="damaged_in_transit",
        justification="Approved for alex.rivera@example.com damaged shipment.",
        tool_context=approve_ctx,
    )
    assert approved["status"] == "completed"
    assert approved["refund_id"].startswith("REF-")
    assert "[REDACTED_EMAIL]" in LEDGER.refunds[0]["justification"]


def test_escalation_hitl_and_policy_search_and_critic_exit() -> None:
    assert escalation_requires_confirmation("ORD-1003", "P1", "Over $500", "m@example.com") is True
    assert escalation_requires_confirmation("ORD-1004", "P2", "Return window", "c@example.com") is False

    pause_ctx = FakeToolContext(confirmation=None)
    p1 = create_escalation_ticket(
        order_id="ORD-1003",
        severity="P1",
        summary="High-value order exceeds $500 direct refund limit.",
        customer_email="morgan.chen@example.com",
        tool_context=pause_ctx,
    )
    assert p1["status"] == "pending_confirmation"

    p2 = create_escalation_ticket(
        order_id="ORD-1004",
        severity="P2",
        summary="Customer requested return exception past 30-day window.",
        customer_email="casey.morales@example.com",
        tool_context=FakeToolContext(),
    )
    assert p2["status"] == "completed"
    assert p2["ticket_id"].startswith("ESC-")

    kb = search_support_policy_kb("refund cap", category="refunds")
    assert kb["status"] == "ok"
    assert kb["match_count"] >= 1

    critic_ctx = FakeToolContext()
    approved = approve_resolution_draft("APPROVED", "All checks passed.", tool_context=critic_ctx)
    assert approved["status"] == "ok"
    assert critic_ctx.actions.escalate is True


@pytest.mark.asyncio
async def test_guardrail_plugin_and_async_memory_consolidation() -> None:
    plugin = GuardrailAndTelemetryPlugin(settings=Settings(max_refund_limit_usd=500.0))
    fake_tool = SimpleNamespace(name="issue_customer_refund")
    ctx = FakeToolContext()

    blocked = await plugin.before_tool_callback(
        tool=fake_tool,
        tool_args={"order_id": "ORD-1003", "amount_usd": 740.0},
        tool_context=ctx,
    )
    assert blocked is not None
    assert blocked["error_code"] == "REFUND_CAP_EXCEEDED"

    allowed = await plugin.before_tool_callback(
        tool=SimpleNamespace(name="lookup_customer_order"),
        tool_args={"order_id": "ORD-1001", "customer_email": "alex.rivera@example.com"},
        tool_context=ctx,
    )
    assert allowed is None
    outcome = await plugin.after_tool_callback(
        tool=SimpleNamespace(name="lookup_customer_order"),
        tool_args={"order_id": "ORD-1001"},
        tool_context=ctx,
        result={"status": "ok", "email": "alex.rivera@example.com"},
    )
    assert outcome is not None
    assert outcome["email"] == "[REDACTED_EMAIL]"

    fake_session = SimpleNamespace(
        id="sess-mem-1",
        events=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text="My email is alex.rivera@example.com")]
                )
            )
        ],
    )
    fake_memory_service = mock.AsyncMock()
    task = schedule_async_memory_consolidation(
        fake_memory_service,
        fake_session,
        redactor=PiiRedactor(),
    )
    assert task is not None
    await asyncio.wait_for(task, timeout=5.0)
    fake_memory_service.add_session_to_memory.assert_awaited_once()
    assert "[REDACTED_EMAIL]" in fake_session.events[0].content.parts[0].text
    redact_session_events_for_memory(fake_session, PiiRedactor())
