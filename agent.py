"""Multi-agent ADK orchestration, strategic Flash/Pro routing, and App-level AgentOps config."""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App, EventsCompactionConfig, ResumabilityConfig
from google.adk.plugins import (
    GlobalInstructionPlugin,
    LoggingPlugin,
    ReflectAndRetryToolPlugin,
)
from google.adk.tools import FunctionTool
from google.adk.tools.preload_memory_tool import PreloadMemoryTool
from google.genai import types

from support_desk_agent.config import Settings, get_settings
from support_desk_agent.observability import configure_observability
from support_desk_agent.plugins import GuardrailAndTelemetryPlugin
from support_desk_agent.prompts import (
    COORDINATOR_INSTRUCTION,
    GLOBAL_CONSTITUTION_INSTRUCTION,
    INTAKE_AND_LOOKUP_INSTRUCTION,
    POLICY_CRITIC_INSTRUCTION,
    RESOLUTION_DRAFTER_INSTRUCTION,
    RESPONSE_FORMATTER_INSTRUCTION,
)
from support_desk_agent.schemas import SupportResolutionOutput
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


def _build_safety_config(temperature: float) -> types.GenerateContentConfig:
    """Construct explicit Gemini safety settings enforced alongside policy plugins."""
    return types.GenerateContentConfig(
        temperature=temperature,
        safety_settings=[
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                threshold=types.HarmBlockThreshold.BLOCK_LOW_AND_ABOVE,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                threshold=types.HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                threshold=types.HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
            ),
        ],
    )


def build_agent_app(settings: Settings | None = None) -> tuple[LlmAgent, App]:
    """Assemble the multi-agent hierarchy and production ADK App container."""
    cfg = settings or get_settings()
    configure_observability(cfg)

    # 1. Fast Flash specialist for read-only order lookup, eligibility checks, and policy search.
    intake_and_lookup_agent = LlmAgent(
        name="intake_and_lookup_agent",
        model=cfg.models.fast_model,
        description=(
            "Fast specialist for looking up synthetic customer orders, evaluating refund "
            "eligibility, and searching support policies."
        ),
        instruction=INTAKE_AND_LOOKUP_INSTRUCTION,
        tools=[
            FunctionTool(func=lookup_customer_order),
            FunctionTool(func=check_refund_eligibility),
            FunctionTool(func=search_support_policy_kb),
        ],
        output_key="lookup_summary",
        generate_content_config=_build_safety_config(temperature=0.1),
    )

    # 2. Pro reasoning specialist for multi-constraint resolution drafting and gated tool calls.
    resolution_drafter_agent = LlmAgent(
        name="resolution_drafter_agent",
        model=cfg.models.reasoning_model,
        description=(
            "Senior reasoning agent that synthesizes policy rules and order facts to draft "
            "resolutions and invoke confirmation-gated refund or escalation tools."
        ),
        instruction=RESOLUTION_DRAFTER_INSTRUCTION,
        tools=[
            FunctionTool(func=check_refund_eligibility),
            FunctionTool(
                func=issue_customer_refund,
                require_confirmation=refund_requires_confirmation,
            ),
            FunctionTool(
                func=create_escalation_ticket,
                require_confirmation=escalation_requires_confirmation,
            ),
        ],
        output_key="draft_resolution",
        generate_content_config=_build_safety_config(temperature=0.2),
    )

    # 3. Fast Flash self-evaluation critic gating every drafted resolution before delivery.
    policy_critic_agent = LlmAgent(
        name="policy_critic_agent",
        model=cfg.models.fast_model,
        description=(
            "Automated self-evaluation critic verifying factual grounding, policy compliance, "
            "and PII hygiene before approving a resolution draft."
        ),
        instruction=POLICY_CRITIC_INSTRUCTION,
        tools=[FunctionTool(func=approve_resolution_draft)],
        output_key="critic_feedback",
        generate_content_config=_build_safety_config(temperature=0.0),
    )

    # 4. Generator-critic loop capping refinement at 3 passes.
    resolution_refinement_loop = LoopAgent(
        name="resolution_refinement_loop",
        description="Iteratively drafts and policy-checks customer resolutions until approved.",
        sub_agents=[resolution_drafter_agent, policy_critic_agent],
        max_iterations=3,
    )

    # 5. Tool-free structured formatter enforcing strict JSON output_schema with zero context bloat.
    response_formatter_agent = LlmAgent(
        name="response_formatter_agent",
        model=cfg.models.fast_model,
        description=(
            "Formats the critic-approved resolution into the strict SupportResolutionOutput schema."
        ),
        instruction=RESPONSE_FORMATTER_INSTRUCTION,
        include_contents="none",
        output_schema=SupportResolutionOutput,
        output_key="final_structured_resolution",
        generate_content_config=_build_safety_config(temperature=0.0),
    )

    # 6. Sequential resolution pipeline: refine -> critic gate -> structured JSON output.
    support_resolution_pipeline = SequentialAgent(
        name="support_resolution_pipeline",
        description=(
            "End-to-end resolution pipeline combining Pro reasoning, HITL-gated mutations, "
            "self-evaluation critique, and strict JSON output formatting."
        ),
        sub_agents=[resolution_refinement_loop, response_formatter_agent],
    )

    # 7. Root coordinator using Flash for low-latency intent routing and memory preloading.
    coordinator = LlmAgent(
        name="support_desk_coordinator",
        model=cfg.models.fast_model,
        description=(
            "Root coordinator for Northstar Supply Co. Enterprise Support Desk handling "
            "policy Q&A directly and routing order inquiries and refund/escalation workflows."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=[
            PreloadMemoryTool(),
            FunctionTool(func=search_support_policy_kb),
        ],
        sub_agents=[
            intake_and_lookup_agent,
            support_resolution_pipeline,
        ],
        generate_content_config=_build_safety_config(temperature=0.1),
    )

    # 8. App-level AgentOps wiring: constitution plugin, guardrails/telemetry, retries,
    #    event compaction, context caching, and resumability for HITL confirmations.
    agent_app = App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=[
            GlobalInstructionPlugin(global_instruction=GLOBAL_CONSTITUTION_INSTRUCTION),
            GuardrailAndTelemetryPlugin(settings=cfg),
            ReflectAndRetryToolPlugin(
                max_retries=2,
                throw_exception_if_retry_exceeded=False,
            ),
            LoggingPlugin(),
        ],
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=6,
            overlap_size=2,
            token_threshold=12000,
            event_retention_size=4,
        ),
        context_cache_config=ContextCacheConfig(
            cache_intervals=10,
            ttl_seconds=1800,
            min_tokens=4096,
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return coordinator, agent_app


root_agent, app = build_agent_app()
