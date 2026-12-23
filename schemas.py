"""Explicit Pydantic v2 input/output schemas and domain enums for strict LLM validation."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OrderStatus(str, Enum):
    """Lifecycle states of a synthetic customer order."""

    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


class RefundReasonCode(str, Enum):
    """Allowlisted refund reason codes enforced by policy."""

    DAMAGED_IN_TRANSIT = "damaged_in_transit"
    WRONG_ITEM = "wrong_item"
    MISSING_PARTS = "missing_parts"
    DUPLICATE_CHARGE = "duplicate_charge"
    NO_LONGER_NEEDED = "no_longer_needed"


class TicketSeverity(str, Enum):
    """Escalation ticket severity tiers."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class PolicyCategory(str, Enum):
    """Supported policy knowledge base categories."""

    REFUNDS = "refunds"
    SHIPPING = "shipping"
    ESCALATIONS = "escalations"
    SECURITY = "security"


class OrderLookupInput(BaseModel):
    """Validated parameters for looking up a synthetic order."""

    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}$",
        description="Synthetic order identifier matching format ORD-XXXX (e.g., ORD-1001).",
    )
    customer_email: str | None = Field(
        default=None,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        description="Optional customer email address used to double-check order ownership.",
    )


class RefundEligibilityInput(BaseModel):
    """Validated parameters for evaluating refund eligibility."""

    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}$",
        description="Synthetic order identifier matching format ORD-XXXX.",
    )
    reason_code: RefundReasonCode = Field(
        ...,
        description="Standardized reason code for the refund request.",
    )


class RefundRequestInput(BaseModel):
    """Validated parameters for issuing a synthetic customer refund."""

    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}$",
        description="Synthetic order identifier matching format ORD-XXXX.",
    )
    amount_usd: float = Field(
        ...,
        gt=0.0,
        le=500.0,
        description="Refund amount in USD, strictly greater than 0 and at most 500.00.",
    )
    reason_code: RefundReasonCode = Field(
        ...,
        description="Standardized reason code justifying the refund.",
    )
    justification: str = Field(
        ...,
        min_length=10,
        max_length=500,
        description="Concise audit justification for the refund ledger.",
    )


class EscalationTicketInput(BaseModel):
    """Validated parameters for opening a support escalation ticket."""

    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}$",
        description="Related synthetic order identifier matching format ORD-XXXX.",
    )
    severity: TicketSeverity = Field(
        ...,
        description="Incident priority tier (P0/P1 require human confirmation).",
    )
    summary: str = Field(
        ...,
        min_length=10,
        max_length=400,
        description="PII-free summary of the issue and requested specialist action.",
    )
    customer_email: str = Field(
        ...,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        description="Synthetic customer contact email for ticket updates.",
    )


class PolicySearchInput(BaseModel):
    """Validated parameters for querying the support policy knowledge base."""

    model_config = ConfigDict(extra="forbid")

    topic: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Search phrase describing the policy question.",
    )
    category: PolicyCategory | None = Field(
        default=None,
        description="Optional policy category filter.",
    )


class SupportResolutionOutput(BaseModel):
    """Strict structured response emitted by the final formatter agent."""

    model_config = ConfigDict(extra="forbid")

    resolution_status: Literal[
        "resolved",
        "pending_human_confirmation",
        "escalated",
        "needs_more_info",
    ] = Field(..., description="Final disposition of the customer request.")
    order_id: str | None = Field(
        default=None,
        description="Verified order identifier (ORD-XXXX) if applicable.",
    )
    action_taken: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Short summary of the concrete action completed or queued.",
    )
    action_reference_id: str | None = Field(
        default=None,
        description="Refund reference ID (REF-...) or escalation ticket ID (ESC-...) if created.",
    )
    customer_message: str = Field(
        ...,
        min_length=10,
        max_length=1500,
        description="Polite, grounded, PII-free response ready to show the customer.",
    )
    next_steps: list[str] = Field(
        default_factory=list,
        description="Ordered list of follow-up actions and expected SLA windows.",
    )
