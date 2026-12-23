"""100% synthetic fixture datastore for Northstar Supply Co. support workflows.

Contains exclusively fictional orders, policies, and runtime ledgers with RFC 2606
``@example.com`` addresses so the repository remains strictly external-safe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SyntheticOrder:
    """Fictional order record used for local development and evaluation."""

    order_id: str
    customer_name: str
    customer_email: str
    status: str
    items: list[str]
    total_usd: float
    days_since_delivery: int | None
    carrier_note: str


SYNTHETIC_ORDERS: dict[str, SyntheticOrder] = {
    "ORD-1001": SyntheticOrder(
        order_id="ORD-1001",
        customer_name="Alex Rivera",
        customer_email="alex.rivera@example.com",
        status="delivered",
        items=["Ergonomic Standing Desk Converter", "USB-C Dock Pro"],
        total_usd=189.50,
        days_since_delivery=6,
        carrier_note="Delivered to front desk; outer box noted as dented on arrival.",
    ),
    "ORD-1002": SyntheticOrder(
        order_id="ORD-1002",
        customer_name="Jordan Patel",
        customer_email="jordan.patel@example.com",
        status="delivered",
        items=["Mechanical Keyboard (Tactile)"],
        total_usd=18.99,
        days_since_delivery=4,
        carrier_note="Delivered cleanly to loading bay.",
    ),
    "ORD-1003": SyntheticOrder(
        order_id="ORD-1003",
        customer_name="Morgan Chen",
        customer_email="morgan.chen@example.com",
        status="delivered",
        items=["Conference Room Display Kit (4K)", "Wall Mount Bracket"],
        total_usd=740.00,
        days_since_delivery=11,
        carrier_note="Signed at reception; mounting kit reported incomplete.",
    ),
    "ORD-1004": SyntheticOrder(
        order_id="ORD-1004",
        customer_name="Casey Morales",
        customer_email="casey.morales@example.com",
        status="delivered",
        items=["Acoustic Desk Divider Set"],
        total_usd=115.00,
        days_since_delivery=47,
        carrier_note="Delivered 47 days ago; outside standard 30-day return window.",
    ),
}

SYNTHETIC_POLICY_KB: list[dict[str, str]] = [
    {
        "policy_id": "POL-REF-01",
        "category": "refunds",
        "title": "Standard 30-Day Return and Refund Window",
        "content": (
            "Delivered orders are eligible for a standard refund within 30 calendar days of "
            "delivery. Damaged-in-transit, wrong-item, missing-parts, and duplicate-charge claims "
            "qualify for a full refund with zero restocking fee."
        ),
    },
    {
        "policy_id": "POL-REF-02",
        "category": "refunds",
        "title": "Refund Approval Thresholds and Hard Cap",
        "content": (
            "Refunds under $25.00 USD may be auto-approved after eligibility verification. "
            "Refunds from $25.00 to $500.00 USD require explicit human confirmation before "
            "disbursement. Any refund above $500.00 USD cannot be issued directly by support "
            "agents and must be escalated via a P1 ticket to Finance Operations."
        ),
    },
    {
        "policy_id": "POL-ESC-01",
        "category": "escalations",
        "title": "Escalation Priority Tiers and Response SLAs",
        "content": (
            "P0 (critical billing or safety outage, 1-hour SLA) and P1 (high-value refund "
            "override or damaged enterprise shipment > $500, 4-hour SLA) require human supervisor "
            "confirmation before creation. P2 (1 business day) and P3 (3 business days) can be "
            "opened automatically."
        ),
    },
    {
        "policy_id": "POL-SHIP-01",
        "category": "shipping",
        "title": "Transit Damage and Carrier Claims",
        "content": (
            "When a carrier delivery note documents exterior damage or missing components within "
            "30 days of delivery, no return shipping label is required prior to initiating a "
            "replacement or approved refund."
        ),
    },
    {
        "policy_id": "POL-SEC-01",
        "category": "security",
        "title": "Customer Data Minimization and PII Scrubbing",
        "content": (
            "Never persist raw phone numbers, credit card numbers, or government IDs in tickets, "
            "logs, or long-term memory. All telemetry and memory writes must pass through active "
            "PII redaction."
        ),
    },
]


@dataclass
class SupportLedger:
    """In-process synthetic ledger tracking issued refunds and escalation tickets."""

    refunds: list[dict[str, Any]] = field(default_factory=list)
    tickets: list[dict[str, Any]] = field(default_factory=list)

    def reset(self) -> None:
        self.refunds.clear()
        self.tickets.clear()

    def record_refund(self, record: dict[str, Any]) -> dict[str, Any]:
        refund_id = f"REF-{len(self.refunds) + 5001}"
        entry = {"refund_id": refund_id, **record}
        self.refunds.append(entry)
        return entry

    def record_ticket(self, record: dict[str, Any]) -> dict[str, Any]:
        ticket_id = f"ESC-{len(self.tickets) + 9001}"
        entry = {"ticket_id": ticket_id, **record}
        self.tickets.append(entry)
        return entry


LEDGER = SupportLedger()
