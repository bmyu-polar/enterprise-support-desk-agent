# Enterprise Support Desk Agent (Google ADK + Vertex AI)

A strictly synthetic, production-structured multi-agent **Enterprise Support Desk** for fictional B2B catalog **Northstar Supply Co.**, built with the **Google Agent Development Kit (ADK-Python)**, **Vertex AI**, **OpenTelemetry**, **Cloud Secret Manager**, and **Terraform**.

> All orders, personas (`@example.com`), policies, and refund/ticket ledgers in this repository are 100% synthetic demo fixtures.

## Architecture Overview

```text
Customer Request
       │
       ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ ADK App (`enterprise_support_desk`)                                      │
│  • Plugins: GlobalInstructionPlugin, GuardrailAndTelemetryPlugin,        │
│             ReflectAndRetryToolPlugin, LoggingPlugin                     │
│  • Context: EventsCompactionConfig + ContextCacheConfig                  │
│  • HITL:    ResumabilityConfig(is_resumable=True)                        │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     ▼
                  ┌──────────────────────────────────────┐
                  │ support_desk_coordinator (Flash)     │
                  │  • PreloadMemoryTool                 │
                  │  • search_support_policy_kb          │
                  └───────────┬──────────────┬───────────┘
                              │              │
              Read-only triage│              │Refund / Escalation workflow
                              ▼              ▼
       ┌──────────────────────────┐   ┌─────────────────────────────────────┐
       │ intake_and_lookup_agent  │   │ support_resolution_pipeline         │
       │ (Flash)                  │   │ (SequentialAgent)                   │
       │ • lookup_customer_order  │   │  1. resolution_refinement_loop      │
       │ • check_refund_eligib... │   │     (LoopAgent, max_iterations=3):  │
       │ • search_support_poli... │   │     • resolution_drafter (Pro)      │
       └──────────────────────────┘   │       [HITL-gated refund/ticket]    │
                                      │     • policy_critic_agent (Flash)   │
                                      │       [approve_resolution_draft]    │
                                      │  2. response_formatter_agent        │
                                      │     (Flash, include_contents="none",│
                                      │      output_schema=SupportRes...)   │
                                      └─────────────────────────────────────┘
```

## AgentOps Coverage Summary

| Pillar | Implementation in This Repository |
| --- | --- |
| **1. Tool & Interface Design** | Six `verb_object` tools in `support_desk_agent/tools.py` with Google-style docstrings, strict Pydantic v2 models + `Enum`/`Literal` constraints (`schemas.py`), guided error recovery dicts, and `ReflectAndRetryToolPlugin`. |
| **2. Context & Memory** | Dedicated prompt constitution (`prompts.py`) + `GlobalInstructionPlugin`, `EventsCompactionConfig` + `ContextCacheConfig` + `include_contents="none"` formatter, persistent `VertexAiSessionService` / `DatabaseSessionService` + `VertexAiMemoryBankService` (`memory.py`), and off-path `asyncio.create_task` + FastAPI `BackgroundTasks` memory consolidation. |
| **3. Orchestration & Logic** | Coordinator + `SequentialAgent` + generator-critic `LoopAgent` (`agent.py`), config-driven Flash (`gemini-3.8-flash`) vs. Pro (`gemini-3.1-pro-preview`) routing (`config.py`), `GuardrailAndTelemetryPlugin` + Gemini `SafetySetting` + optional Model Armor hook (`security.py`, `plugins.py`), and `ResumabilityConfig` + `FunctionTool(require_confirmation=...)` + `tool_context.request_confirmation(...)` gates on refunds >= $25 and P0/P1 escalations. |
| **4. Observability & Tracing** | Structured JSON logging via `structlog` + optional Cloud Logging (`observability.py`, zero `print()` calls), correlated `tool_execution_intent` / `tool_execution_outcome` logs with latency (`plugins.py`), OpenTelemetry `TracerProvider` + `CloudTraceSpanExporter` + `--trace_to_cloud` + `AdkApp(enable_tracing=True)`, and active PII scrubbing (`PiiRedactor` with Cloud DLP `deidentify_content` + deterministic regex fallback) across logs, model callbacks, tools, and memory writes. |
| **5. Infrastructure & CI/CD** | Golden ADK EvalSet (`support_desk_agent/eval/support_desk.evalset.json`), regression test file (`support_desk.test.json`), thresholds (`test_config.json`), `AgentEvaluator` + Vertex AI `EvalTask` (`run_vertex_eval.py`), Terraform IaC (`deployment/terraform/`), GitHub Actions CI (`.github/workflows/ci.yml`), `Dockerfile`, `Makefile`, and Cloud Secret Manager injection (`SecretProvider` + Terraform `secret_key_ref`). |

## Quick Start (Local Development)

### Prerequisites
- Python 3.11+ and [`uv`](https://docs.astral.sh/uv/)
- Google Cloud SDK (`gcloud`) authenticated with Application Default Credentials (`gcloud auth application-default login`)
- Optional: `google-agents-cli` (`uv tool install google-agents-cli --upgrade`) and Terraform >= 1.6

### 1. Install Dependencies & Configure Environment

```bash
cp .env.example .env
# Edit .env with your Google Cloud project ID (keep GOOGLE_CLOUD_LOCATION=global for Gemini 3 models)
uv sync --extra dev
```

### 2. Run Linting, Unit Tests, and Golden Evaluations

```bash
# Lint with Ruff
make lint

# Run offline & unit test suites
make test-offline
make test

# Run ADK golden dataset evaluation (requires Vertex AI ADC or GEMINI_API_KEY)
make eval
```

### 3. Run Locally with Persistent Sessions & Tracing

```bash
# Launch ADK Web UI backed by persistent SQLite sessions and Cloud Trace export
make run-web

# Or run the FastAPI HTTP service directly
uv run uvicorn support_desk_agent.runtime:create_fastapi_app --factory --host 127.0.0.1 --port 8080
```

## Deployment Workflows

### Option A: Deploy to Vertex AI Agent Engine (`adk deploy` / `agents-cli`)

You can scaffold or deploy using the Google Agents CLI (`uvx google-agents-cli setup`) or `adk deploy`:

```bash
# Using ADK CLI with managed sessions and Cloud Trace enabled
make deploy-agent-engine PROJECT_ID=your-gcp-project-id REGION=us-central1

# Or via the Python deployment script (uses AdkApp(enable_tracing=True))
uv run python deployment/deploy_agent_engine.py \
  --project your-gcp-project-id \
  --location us-central1 \
  --staging-bucket gs://your-gcp-project-id-support-desk-staging
```

### Option B: Provision Infrastructure with Terraform & Deploy Authenticated Cloud Run

1. Populate Secret Manager secrets before deploying (never commit credentials):

```bash
printf '%s' 'postgresql+asyncpg://USER:PASSWORD@HOST:5432/support_desk' | \
  gcloud secrets versions add support-desk-session-db-url --data-file=-
```

2. Validate and apply Terraform (provisions APIs, least-privilege service account, IAM bindings, Secret Manager secrets, Artifact Registry, GCS bucket, and authenticated Cloud Run with `cpu_idle = false` for background async memory tasks):

```bash
make tf-validate
terraform -chdir=deployment/terraform apply \
  -var="project_id=your-gcp-project-id" \
  -var="region=us-central1" \
  -var="container_image=us-central1-docker.pkg.dev/your-gcp-project-id/support-desk-agents/support-desk:latest"
```

3. Access the authenticated Cloud Run service locally without exposing `allUsers`:

```bash
gcloud run services proxy enterprise-support-desk-agent --region=us-central1 --port=8080
```

## Repository Structure

```text
.
├── .env.example
├── .github/workflows/ci.yml
├── .gitignore
├── Dockerfile
├── Makefile
├── README.md
├── pyproject.toml
├── deployment/
│   ├── deploy_agent_engine.py
│   └── terraform/
│       ├── main.tf
│       ├── outputs.tf
│       └── variables.tf
├── support_desk_agent/
│   ├── __init__.py
│   ├── agent.py
│   ├── config.py
│   ├── memory.py
│   ├── observability.py
│   ├── plugins.py
│   ├── prompts.py
│   ├── runtime.py
│   ├── schemas.py
│   ├── security.py
│   ├── store.py
│   ├── tools.py
│   └── eval/
│       ├── run_vertex_eval.py
│       ├── support_desk.evalset.json
│       ├── support_desk.test.json
│       └── test_config.json
└── tests/
    ├── __init__.py
    ├── test_core_offline.py
    ├── test_eval_suite.py
    └── test_tools_and_schemas.py
```
