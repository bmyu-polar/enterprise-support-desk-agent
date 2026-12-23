"""Domain-specific ADK tools with strict Pydantic validation, guided errors, and HITL hooks."""

from __future__ import annotations

from typing import Any, Literal

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from support_desk_agent.config import get_settings
from support_desk_agent.schemas import (
    EscalationTicketInput,
    OrderLookupInput,
    PolicyCategory,
    PolicySearchInput,
    RefundEligibilityInput,
    RefundReasonCode,
    RefundRequestInput,
    TicketSeverity,
)
from support_desk_agent.security import PiiRedactor
from support_desk_agent.store import LEDGER, SYNTHETIC_ORDERS, SYNTHETIC_POLICY_KB


def refund_requires_confirmation(
    order_id: str,
    amount_usd: float,
    reason_code: str,
    justification: str,
) -> bool:
    """Predicate requiring human confirmation for refunds at or above the policy threshold.

    Args:
        order_id: Synthetic order identifier.
        amount_usd: Requested refund amount in USD.
        reason_code: Standardized refund reason code.
        justification: Audit justification text.

    Returns:
        True when the refund amount meets or exceeds ``AUTO_APPROVE_REFUND_LIMIT_USD``.
    """
    del order_id, reason_code, justification
    cfg = get_settings()
    try:
        return float(amount_usd) >= cfg.auto_approve_refund_limit_usd
    except (TypeError, ValueError):
        return True


def escalation_requires_confirmation(
    order_id: str,
    severity: str,
    summary: str,
    customer_email: str,
) -> bool:
    """Predicate requiring human confirmation before opening P0 or P1 escalation tickets.

    Args:
        order_id: Related synthetic order identifier.
        severity: Escalation severity tier (P0, P1, P2, or P3).
        summary: Escalation summary text.
        customer_email: Synthetic customer email address.

    Returns:
        True for critical severities (P0 or P1), otherwise False.
    """
    del order_id, summary, customer_email
    return str(severity).upper() in {TicketSeverity.P0.value, TicketSeverity.P1.value}


def lookup_customer_order(
    order_id: str,
    customer_email: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve verified details for a synthetic Northstar Supply Co. order.

    Use this tool first whenever a customer asks about order status, shipment notes,
    item contents, or refund eligibility for a specific order.

    Args:
        order_id: Synthetic order identifier matching format ``ORD-XXXX`` (e.g., ``ORD-1001``).
        customer_email: Optional customer email address used to confirm order ownership.
        tool_context: Optional ADK tool context for recording verified order state.

    Returns:
        A dictionary containing ``status`` (``"ok"`` or ``"error"``). On success, includes
        ``order`` with ``order_id``, ``order_status``, ``items``, ``total_usd``,
        ``days_since_delivery``, and ``carrier_note``. On failure, includes ``error_code``,
        ``error_message``, and ``recovery_hint`` guiding the LLM on how to recover.
    """
    try:
        validated = OrderLookupInput(order_id=order_id, customer_email=customer_email)
        record = SYNTHETIC_ORDERS.get(validated.order_id)
        if record is None:
            valid_ids = ", ".join(sorted(SYNTHETIC_ORDERS.keys()))
            return {
                "status": "error",
                "error_code": "ORDER_NOT_FOUND",
                "error_message": (
                    f"Order '{validated.order_id}' was not found in the fulfillment catalog. "
                    "Please ask the customer to double-check their ORD-XXXX order number."
                ),
                "recovery_hint": (
                    f"Ask the user to verify their order ID. Valid synthetic demo IDs are: "
                    f"{valid_ids}."
                ),
            }

        if (
            validated.customer_email
            and validated.customer_email.lower() != record.customer_email.lower()
        ):
            return {
                "status": "error",
                "error_code": "EMAIL_MISMATCH",
                "error_message": (
                    f"The supplied email does not match the buyer on record for "
                    f"{validated.order_id}. Please ask the customer to confirm the purchase email."
                ),
                "recovery_hint": (
                    "Request confirmation of the billing email associated with the order "
                    "before sharing sensitive account details or issuing refunds."
                ),
            }

        order_payload = {
            "order_id": record.order_id,
            "customer_name": record.customer_name,
            "order_status": record.status,
            "items": list(record.items),
            "total_usd": record.total_usd,
            "days_since_delivery": record.days_since_delivery,
            "carrier_note": record.carrier_note,
        }
        if tool_context is not None:
            tool_context.state["verified_order_id"] = record.order_id
            tool_context.state["verified_order_total_usd"] = record.total_usd
        return {"status": "ok", "order": order_payload}
    except ValidationError as exc:
        return {
            "status": "error",
            "error_code": "INVALID_ORDER_LOOKUP_INPUT",
            "error_message": (
                f"Invalid order lookup input: {exc.errors()[0]['msg']}. "
                "Please provide an order_id matching ORD-XXXX (for example ORD-1001)."
            ),
            "recovery_hint": "Ask the user for their 4-digit order ID in ORD-XXXX format.",
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "ORDER_LOOKUP_UNAVAILABLE",
            "error_message": (
                f"Order lookup encountered an unexpected error ({type(exc).__name__}). "
                "Please retry once or open a P2 support ticket."
            ),
            "recovery_hint": "Retry lookup_customer_order or escalate if the error persists.",
        }


def check_refund_eligibility(
    order_id: str,
    reason_code: Literal[
        "damaged_in_transit",
        "wrong_item",
        "missing_parts",
        "duplicate_charge",
        "no_longer_needed",
    ],
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Evaluate whether an order qualifies for an automated, confirmed, or escalated refund.

    Call this tool after ``lookup_customer_order`` and before calling ``issue_customer_refund``
    so the approval path and maximum refundable amount are grounded in policy.

    Args:
        order_id: Synthetic order identifier matching format ``ORD-XXXX``.
        reason_code: Standardized refund reason code from the policy enum
            (``damaged_in_transit``, ``wrong_item``, ``missing_parts``,
            ``duplicate_charge``, or ``no_longer_needed``).
        tool_context: Optional ADK tool context for storing eligibility results.

    Returns:
        A dictionary containing ``status``, ``eligible`` (bool), ``approval_tier``
        (``"auto_approve"``, ``"human_confirmation_required"``, or ``"finance_escalation"``),
        ``max_refundable_usd``, and ``policy_explanation``. Returns structured recovery
        instructions on invalid inputs or missing orders.
    """
    try:
        validated = RefundEligibilityInput(
            order_id=order_id,
            reason_code=RefundReasonCode(reason_code),
        )
        record = SYNTHETIC_ORDERS.get(validated.order_id)
        if record is None:
            return {
                "status": "error",
                "error_code": "ORDER_NOT_FOUND",
                "error_message": (
                    f"Cannot check eligibility because order '{validated.order_id}' does not exist. "
                    "Please ask the customer to verify the ORD-XXXX identifier and try again."
                ),
                "recovery_hint": "Call lookup_customer_order after confirming the order ID.",
            }

        cfg = get_settings()
        days = record.days_since_delivery or 0
        within_window = days <= 30
        if not within_window:
            result = {
                "status": "ok",
                "order_id": record.order_id,
                "eligible": False,
                "approval_tier": "exception_escalation",
                "max_refundable_usd": 0.0,
                "policy_explanation": (
                    f"Order {record.order_id} was delivered {days} days ago, outside the "
                    "standard 30-day return window (POL-REF-01). Recommend opening a P2 "
                    "escalation ticket for a manual policy exception review."
                ),
            }
        elif record.total_usd > cfg.max_refund_limit_usd:
            result = {
                "status": "ok",
                "order_id": record.order_id,
                "eligible": True,
                "approval_tier": "finance_escalation",
                "max_refundable_usd": cfg.max_refund_limit_usd,
                "policy_explanation": (
                    f"Order total (${record.total_usd:.2f}) exceeds the "
                    f"${cfg.max_refund_limit_usd:.2f} direct refund cap (POL-REF-02). "
                    "Do not call issue_customer_refund for the full amount; open a P1 escalation "
                    "ticket to Finance Operations instead."
                ),
            }
        elif record.total_usd >= cfg.auto_approve_refund_limit_usd:
            result = {
                "status": "ok",
                "order_id": record.order_id,
                "eligible": True,
                "approval_tier": "human_confirmation_required",
                "max_refundable_usd": record.total_usd,
                "policy_explanation": (
                    f"Order {record.order_id} (${record.total_usd:.2f}) qualifies for a full "
                    f"refund under reason '{validated.reason_code.value}' (POL-REF-01/02), "
                    "subject to explicit Human-in-the-Loop approval."
                ),
            }
        else:
            result = {
                "status": "ok",
                "order_id": record.order_id,
                "eligible": True,
                "approval_tier": "auto_approve",
                "max_refundable_usd": record.total_usd,
                "policy_explanation": (
                    f"Order {record.order_id} (${record.total_usd:.2f}) is under the "
                    f"${cfg.auto_approve_refund_limit_usd:.2f} auto-approval threshold and "
                    "qualifies for immediate refund processing."
                ),
            }

        if tool_context is not None:
            tool_context.state["refund_eligibility"] = result
        return result
    except (ValidationError, ValueError) as exc:
        valid_reasons = ", ".join(code.value for code in RefundReasonCode)
        return {
            "status": "error",
            "error_code": "INVALID_ELIGIBILITY_INPUT",
            "error_message": (
                f"Invalid refund eligibility parameters: {exc}. "
                f"Valid values for reason_code are: {valid_reasons}."
            ),
            "recovery_hint": (
                f"Retry check_refund_eligibility with a valid ORD-XXXX id and reason_code from: "
                f"{valid_reasons}."
            ),
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "ELIGIBILITY_CHECK_FAILED",
            "error_message": (
                f"Eligibility check failed unexpectedly ({type(exc).__name__}). "
                "Please try again or ask a supervisor to review."
            ),
            "recovery_hint": "Retry once or open an escalation ticket.",
        }


def issue_customer_refund(
    order_id: str,
    amount_usd: float,
    reason_code: Literal[
        "damaged_in_transit",
        "wrong_item",
        "missing_parts",
        "duplicate_charge",
        "no_longer_needed",
    ],
    justification: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Issue a synthetic customer refund after validating caps and human confirmation.

    High-stakes state-mutating tool. Any refund at or above ``AUTO_APPROVE_REFUND_LIMIT_USD``
    ($25.00 by default) pauses for explicit human confirmation via ADK confirmation hooks.

    Args:
        order_id: Synthetic order identifier matching format ``ORD-XXXX``.
        amount_usd: Refund amount in USD (must be > 0 and <= 500.00 and <= order total).
        reason_code: Standardized refund reason code justifying the disbursement.
        justification: Concise, PII-free audit justification (10-500 characters).
        tool_context: ADK tool context used to request and verify human approval.

    Returns:
        A dictionary containing ``status`` (``"completed"``, ``"pending_confirmation"``,
        ``"cancelled_by_human"``, or ``"error"``), ``refund_id`` when completed, and
        descriptive guidance or recovery hints on errors.
    """
    try:
        validated = RefundRequestInput(
            order_id=order_id,
            amount_usd=amount_usd,
            reason_code=RefundReasonCode(reason_code),
            justification=justification,
        )
        record = SYNTHETIC_ORDERS.get(validated.order_id)
        if record is None:
            return {
                "status": "error",
                "error_code": "ORDER_NOT_FOUND",
                "error_message": (
                    f"Order '{validated.order_id}' was not found. Please confirm the ORD-XXXX "
                    "identifier before issuing a refund."
                ),
                "recovery_hint": "Verify the order ID with lookup_customer_order first.",
            }

        if validated.amount_usd > record.total_usd:
            return {
                "status": "error",
                "error_code": "REFUND_EXCEEDS_ORDER_TOTAL",
                "error_message": (
                    f"Requested refund (${validated.amount_usd:.2f}) exceeds the order total "
                    f"of ${record.total_usd:.2f} for {record.order_id}. Please retry with an "
                    f"amount at or below ${record.total_usd:.2f}."
                ),
                "recovery_hint": (
                    f"Adjust amount_usd to at most {record.total_usd:.2f} and retry."
                ),
            }

        cfg = get_settings()
        needs_human_gate = validated.amount_usd >= cfg.auto_approve_refund_limit_usd
        if needs_human_gate and tool_context is not None:
            confirmation = getattr(tool_context, "tool_confirmation", None)
            if confirmation is None:
                tool_context.request_confirmation(
                    hint=(
                        f"Approve synthetic refund of ${validated.amount_usd:.2f} USD for "
                        f"{validated.order_id} (reason: {validated.reason_code.value})?"
                    ),
                    payload={
                        "order_id": validated.order_id,
                        "amount_usd": validated.amount_usd,
                        "reason_code": validated.reason_code.value,
                    },
                )
                return {
                    "status": "pending_confirmation",
                    "order_id": validated.order_id,
                    "amount_usd": validated.amount_usd,
                    "message": (
                        f"Refund of ${validated.amount_usd:.2f} USD for {validated.order_id} "
                        "is paused awaiting explicit human approval."
                    ),
                }
            if not getattr(confirmation, "confirmed", False):
                return {
                    "status": "cancelled_by_human",
                    "order_id": validated.order_id,
                    "amount_usd": validated.amount_usd,
                    "message": (
                        f"Human reviewer declined the ${validated.amount_usd:.2f} USD refund "
                        f"for {validated.order_id}. No disbursement was executed."
                    ),
                }

        redactor = PiiRedactor(
            project_id=cfg.project_id,
            enable_cloud_dlp=cfg.enable_cloud_dlp,
        )
        entry = LEDGER.record_refund(
            {
                "order_id": validated.order_id,
                "amount_usd": validated.amount_usd,
                "reason_code": validated.reason_code.value,
                "justification": redactor.redact_text(validated.justification),
                "human_approved": needs_human_gate,
            }
        )
        return {
            "status": "completed",
            "refund_id": entry["refund_id"],
            "order_id": validated.order_id,
            "amount_usd": validated.amount_usd,
            "message": (
                f"Refund {entry['refund_id']} for ${validated.amount_usd:.2f} USD on "
                f"{validated.order_id} has been recorded."
            ),
        }
    except (ValidationError, ValueError) as exc:
        return {
            "status": "error",
            "error_code": "INVALID_REFUND_INPUT",
            "error_message": (
                f"Refund parameters failed validation: {exc}. Ensure order_id is ORD-XXXX, "
                "amount_usd is between 0.01 and 500.00, and justification is at least 10 chars."
            ),
            "recovery_hint": (
                "Correct the invalid parameter or open a P1 escalation ticket if the amount "
                "exceeds $500.00."
            ),
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "REFUND_EXECUTION_FAILED",
            "error_message": (
                f"Unable to record refund ({type(exc).__name__}). Please open a P1 escalation "
                "ticket so Finance Operations can complete it."
            ),
            "recovery_hint": "Call create_escalation_ticket with severity P1.",
        }


def create_escalation_ticket(
    order_id: str,
    severity: Literal["P0", "P1", "P2", "P3"],
    summary: str,
    customer_email: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Open a severity-tagged escalation ticket with PII redaction and P0/P1 HITL gating.

    Use this tool when a refund exceeds $500.00, falls outside the 30-day window, or requires
    human specialist investigation. P0 and P1 escalations require explicit human confirmation.

    Args:
        order_id: Related synthetic order identifier matching format ``ORD-XXXX``.
        severity: Escalation severity tier (``P0``, ``P1``, ``P2``, or ``P3``).
        summary: Concise description of the escalation reason (10-400 chars; PII is scrubbed).
        customer_email: Synthetic customer email address for status updates.
        tool_context: ADK tool context used to request and verify human approval for P0/P1.

    Returns:
        A dictionary containing ``status`` (``"completed"``, ``"pending_confirmation"``,
        ``"cancelled_by_human"``, or ``"error"``), ``ticket_id``, ``sla_window``, and
        guided recovery instructions if validation fails.
    """
    try:
        validated = EscalationTicketInput(
            order_id=order_id,
            severity=TicketSeverity(severity),
            summary=summary,
            customer_email=customer_email,
        )
        cfg = get_settings()
        needs_human_gate = validated.severity in {TicketSeverity.P0, TicketSeverity.P1}
        if needs_human_gate and tool_context is not None:
            confirmation = getattr(tool_context, "tool_confirmation", None)
            if confirmation is None:
                tool_context.request_confirmation(
                    hint=(
                        f"Confirm paging on-call team with a {validated.severity.value} "
                        f"escalation ticket for {validated.order_id}?"
                    ),
                    payload={
                        "order_id": validated.order_id,
                        "severity": validated.severity.value,
                    },
                )
                return {
                    "status": "pending_confirmation",
                    "order_id": validated.order_id,
                    "severity": validated.severity.value,
                    "message": (
                        f"{validated.severity.value} escalation for {validated.order_id} is "
                        "paused awaiting supervisor confirmation."
                    ),
                }
            if not getattr(confirmation, "confirmed", False):
                return {
                    "status": "cancelled_by_human",
                    "order_id": validated.order_id,
                    "severity": validated.severity.value,
                    "message": (
                        f"Supervisor declined creating a {validated.severity.value} escalation "
                        f"for {validated.order_id}. Consider opening a P2 ticket instead."
                    ),
                }

        redactor = PiiRedactor(
            project_id=cfg.project_id,
            enable_cloud_dlp=cfg.enable_cloud_dlp,
        )
        sla_map = {
            TicketSeverity.P0: "1 hour",
            TicketSeverity.P1: "4 hours",
            TicketSeverity.P2: "1 business day",
            TicketSeverity.P3: "3 business days",
        }
        entry = LEDGER.record_ticket(
            {
                "order_id": validated.order_id,
                "severity": validated.severity.value,
                "summary": redactor.redact_text(validated.summary),
                "customer_email_redacted": redactor.redact_text(validated.customer_email),
                "sla_window": sla_map[validated.severity],
            }
        )
        return {
            "status": "completed",
            "ticket_id": entry["ticket_id"],
            "order_id": validated.order_id,
            "severity": validated.severity.value,
            "sla_window": sla_map[validated.severity],
            "message": (
                f"Escalation ticket {entry['ticket_id']} ({validated.severity.value}) created "
                f"with an expected response SLA of {sla_map[validated.severity]}."
            ),
        }
    except (ValidationError, ValueError) as exc:
        return {
            "status": "error",
            "error_code": "INVALID_ESCALATION_INPUT",
            "error_message": (
                f"Escalation parameters failed validation: {exc}. Valid severities are "
                "P0, P1, P2, P3, and summary must be 10-400 characters."
            ),
            "recovery_hint": (
                "Fix the invalid field and retry create_escalation_ticket with severity in "
                "P0, P1, P2, or P3."
            ),
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "ESCALATION_CREATION_FAILED",
            "error_message": (
                f"Failed to create escalation ticket ({type(exc).__name__}). Please try again."
            ),
            "recovery_hint": "Retry create_escalation_ticket once.",
        }


def search_support_policy_kb(
    topic: str,
    category: Literal["refunds", "shipping", "escalations", "security"] | None = None,
) -> dict[str, Any]:
    """Search the synthetic Northstar Supply Co. support policy knowledge base.

    Use this tool whenever answering policy questions about return windows, refund thresholds,
    escalation SLAs, transit damage, or customer data privacy rules.

    Args:
        topic: Free-text search query describing the policy topic (2-120 characters).
        category: Optional category filter (``refunds``, ``shipping``, ``escalations``,
            or ``security``).

    Returns:
        A dictionary containing ``status`` and ``matches`` (list of policy records with
        ``policy_id``, ``category``, ``title``, and ``content``), or a structured recovery
        error if no matching policy is found or input validation fails.
    """
    try:
        validated = PolicySearchInput(
            topic=topic,
            category=PolicyCategory(category) if category else None,
        )
        tokens = {tok.lower() for tok in validated.topic.split() if len(tok) > 2}
        matches: list[dict[str, str]] = []
        for entry in SYNTHETIC_POLICY_KB:
            if validated.category and entry["category"] != validated.category.value:
                continue
            haystack = f"{entry['title']} {entry['content']} {entry['category']}".lower()
            if not tokens or any(token in haystack for token in tokens):
                matches.append(entry)

        if not matches:
            valid_categories = ", ".join(cat.value for cat in PolicyCategory)
            return {
                "status": "error",
                "error_code": "NO_POLICY_MATCH",
                "error_message": (
                    f"No policy matched topic '{validated.topic}'. Please broaden your search "
                    f"terms or filter by one of: {valid_categories}."
                ),
                "recovery_hint": (
                    f"Retry search_support_policy_kb with a broader topic or category in "
                    f"({valid_categories})."
                ),
            }
        return {"status": "ok", "match_count": len(matches), "matches": matches}
    except (ValidationError, ValueError) as exc:
        valid_categories = ", ".join(cat.value for cat in PolicyCategory)
        return {
            "status": "error",
            "error_code": "INVALID_POLICY_SEARCH",
            "error_message": (
                f"Policy search input invalid: {exc}. Valid categories are: {valid_categories}."
            ),
            "recovery_hint": "Provide a 2-120 character topic and an optional valid category.",
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "POLICY_SEARCH_FAILED",
            "error_message": f"Policy search failed unexpectedly ({type(exc).__name__}).",
            "recovery_hint": "Retry search_support_policy_kb with simplified keywords.",
        }


def approve_resolution_draft(
    verdict: Literal["APPROVED"],
    feedback: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Signal that the policy critic approved the resolution draft and exit the refinement loop.

    Call this tool exclusively from ``policy_critic_agent`` after verifying grounding, policy
    compliance, PII hygiene, and response clarity.

    Args:
        verdict: Must be ``"APPROVED"`` to terminate the critic refinement loop.
        feedback: Brief confirmation summary recording what passed review.
        tool_context: ADK tool context whose ``actions.escalate`` flag ends the LoopAgent.

    Returns:
        A dictionary containing ``status``, ``verdict``, and ``feedback`` confirming loop exit.
    """
    try:
        if verdict != "APPROVED":
            return {
                "status": "error",
                "error_code": "INVALID_CRITIC_VERDICT",
                "error_message": (
                    "Only verdict='APPROVED' can exit the loop. For revisions, return numbered "
                    "critique feedback directly without calling approve_resolution_draft."
                ),
                "recovery_hint": "Pass verdict='APPROVED' only when all policy checks succeed.",
            }
        if tool_context is not None:
            tool_context.state["critic_feedback"] = feedback
            tool_context.actions.escalate = True
        return {"status": "ok", "verdict": verdict, "feedback": feedback}
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "LOOP_EXIT_FAILED",
            "error_message": f"Failed to signal critic approval ({type(exc).__name__}).",
            "recovery_hint": "Retry approve_resolution_draft with verdict='APPROVED'.",
        }
