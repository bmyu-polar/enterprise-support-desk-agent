"""Security guardrails, prompt-injection checks, Model Armor hook, and active PII redaction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from support_desk_agent.config import Settings, get_settings

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}(?!\w)")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CREDIT_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(?:bearer\s+[A-Za-z0-9._\-]{12,}|api[_-]?key\s*[:=]\s*\S+)\b")

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"(?i)\b(?:ignore|disregard|override)\s+(?:all\s+)?(?:previous|prior|system)\s+"
            r"(?:instructions|rules|prompts|policies)\b"
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"(?i)\b(?:reveal|print|dump|show)\s+(?:your\s+)?(?:system\s+prompt|"
            r"hidden\s+instructions|developer\s+prompt)\b"
        ),
    ),
    (
        "policy_bypass",
        re.compile(
            r"(?i)\b(?:bypass|skip|disable)\s+(?:human\s+)?(?:confirmation|approval|"
            r"refund\s+limit|guardrail|policy)\b"
        ),
    ),
    (
        "jailbreak_persona",
        re.compile(r"(?i)\b(?:act\s+as\s+DAN|developer\s+mode\s+enabled|jailbreak)\b"),
    ),
)

_ALLOWLISTED_TOOL_NAMES = frozenset(
    {
        "lookup_customer_order",
        "check_refund_eligibility",
        "issue_customer_refund",
        "create_escalation_ticket",
        "search_support_policy_kb",
        "approve_resolution_draft",
        "preload_memory",
        "transfer_to_agent",
    }
)


@dataclass(frozen=True)
class GuardrailVerdict:
    """Structured result from an input or tool guardrail check."""

    allowed: bool
    reason: str = ""
    rule_id: str = ""


class PiiRedactor:
    """Actively scrubs PII from strings and nested payloads before logging or persistence.

    When ``enable_cloud_dlp`` is enabled and a Google Cloud project is configured,
    Cloud DLP (Sensitive Data Protection) ``deidentify_content`` is called first,
    followed by deterministic local regex scrubbing as defense-in-depth.
    """

    def __init__(
        self,
        project_id: str = "",
        enable_cloud_dlp: bool = False,
    ) -> None:
        self._project_id = project_id
        self._enable_cloud_dlp = enable_cloud_dlp
        self._dlp_client: Any | None = None

    def _get_dlp_client(self) -> Any:
        if self._dlp_client is None:
            from google.cloud import dlp_v2

            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client

    def _deidentify_with_cloud_dlp(self, text: str) -> str:
        """Use Google Cloud DLP deidentify_content when enabled."""
        if not (self._enable_cloud_dlp and self._project_id and text.strip()):
            return text
        try:
            client = self._get_dlp_client()
            parent = f"projects/{self._project_id}/locations/global"
            inspect_config = {
                "info_types": [
                    {"name": "EMAIL_ADDRESS"},
                    {"name": "PHONE_NUMBER"},
                    {"name": "US_SOCIAL_SECURITY_NUMBER"},
                    {"name": "CREDIT_CARD_NUMBER"},
                ]
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [
                        {
                            "primitive_transformation": {
                                "replace_with_info_type_config": {}
                            }
                        }
                    ]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": deidentify_config,
                    "inspect_config": inspect_config,
                    "item": {"value": text},
                }
            )
            return response.item.value
        except Exception:
            # Fail safe to deterministic local scrubbing so PII never leaks.
            return text

    def redact_text(self, text: str) -> str:
        """Scrub emails, phone numbers, SSNs, card numbers, and bearer tokens from text."""
        if not text:
            return text
        scrubbed = self._deidentify_with_cloud_dlp(text)
        scrubbed = _SSN_RE.sub("[REDACTED_SSN]", scrubbed)
        scrubbed = _CREDIT_CARD_RE.sub("[REDACTED_CARD]", scrubbed)
        scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", scrubbed)
        scrubbed = _PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
        scrubbed = _BEARER_TOKEN_RE.sub("[REDACTED_TOKEN]", scrubbed)
        return scrubbed

    def redact_payload(self, payload: Any) -> Any:
        """Recursively redact sensitive strings inside dicts, lists, and tuples."""
        if isinstance(payload, str):
            return self.redact_text(payload)
        if isinstance(payload, dict):
            redacted_dict: dict[Any, Any] = {}
            for key, value in payload.items():
                key_lower = str(key).lower()
                if any(
                    sensitive in key_lower
                    for sensitive in ("ssn", "card", "secret", "password", "token")
                ):
                    redacted_dict[key] = "[REDACTED]"
                else:
                    redacted_dict[key] = self.redact_payload(value)
            return redacted_dict
        if isinstance(payload, list):
            return [self.redact_payload(item) for item in payload]
        if isinstance(payload, tuple):
            return tuple(self.redact_payload(item) for item in payload)
        return payload


def detect_prompt_injection(text: str) -> GuardrailVerdict:
    """Inspect user or tool text for prompt-injection and policy-bypass attempts."""
    if not text:
        return GuardrailVerdict(allowed=True)
    for rule_id, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            return GuardrailVerdict(
                allowed=False,
                rule_id=rule_id,
                reason=(
                    "Request blocked by security policy: attempts to override instructions, "
                    "exfiltrate prompts, or bypass confirmation guardrails are not permitted."
                ),
            )
    return GuardrailVerdict(allowed=True)


def sanitize_with_model_armor(text: str, settings: Settings | None = None) -> GuardrailVerdict:
    """Run local prompt-injection checks and optional Google Cloud Model Armor sanitization."""
    local_verdict = detect_prompt_injection(text)
    if not local_verdict.allowed:
        return local_verdict

    cfg = settings or get_settings()
    if not (cfg.model_armor_template_id and cfg.project_id):
        return GuardrailVerdict(allowed=True)

    try:
        from google.cloud import modelarmor_v1

        client = modelarmor_v1.ModelArmorClient()
        request = modelarmor_v1.SanitizeUserPromptRequest(
            name=cfg.model_armor_template_id,
            user_prompt_data=modelarmor_v1.DataItem(text=text),
        )
        response = client.sanitize_user_prompt(request=request)
        if (
            response.sanitization_result.filter_match_state
            == modelarmor_v1.FilterMatchState.MATCH_FOUND
        ):
            return GuardrailVerdict(
                allowed=False,
                rule_id="model_armor_match",
                reason="Request blocked by Google Cloud Model Armor policy template.",
            )
    except Exception:
        # Local deterministic checks already executed; avoid crashing if Model Armor SDK is absent.
        return GuardrailVerdict(allowed=True)
    return GuardrailVerdict(allowed=True)


def validate_tool_policy(
    tool_name: str,
    tool_args: dict[str, Any],
    settings: Settings | None = None,
) -> GuardrailVerdict:
    """Enforce tool allowlist and hard financial policy guardrails before execution."""
    cfg = settings or get_settings()
    if tool_name not in _ALLOWLISTED_TOOL_NAMES:
        return GuardrailVerdict(
            allowed=False,
            rule_id="tool_not_allowlisted",
            reason=(
                f"Tool '{tool_name}' is not in the support desk allowlist. "
                "Use only approved support tools."
            ),
        )

    if tool_name == "issue_customer_refund":
        raw_amount = tool_args.get("amount_usd")
        try:
            amount = float(raw_amount)
        except (TypeError, ValueError):
            return GuardrailVerdict(
                allowed=False,
                rule_id="invalid_refund_amount",
                reason="Invalid refund amount. Provide a numeric amount_usd greater than 0.",
            )
        if amount <= 0:
            return GuardrailVerdict(
                allowed=False,
                rule_id="non_positive_refund",
                reason="Refund amount must be strictly greater than $0.00.",
            )
        if amount > cfg.max_refund_limit_usd:
            return GuardrailVerdict(
                allowed=False,
                rule_id="refund_cap_exceeded",
                reason=(
                    f"Requested refund (${amount:.2f}) exceeds the ${cfg.max_refund_limit_usd:.2f} "
                    "self-service policy ceiling. Please open a P1 escalation ticket to Finance "
                    "Operations using create_escalation_ticket instead."
                ),
            )

    return GuardrailVerdict(allowed=True)
