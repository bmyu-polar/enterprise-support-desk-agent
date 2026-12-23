"""Deploy the Enterprise Support Desk ADK App to Vertex AI Agent Engine with Cloud Trace."""

from __future__ import annotations

import argparse
import os

import vertexai
from vertexai import agent_engines
from vertexai.agent_engines import AdkApp

from support_desk_agent.agent import app as adk_app_definition
from support_desk_agent.config import get_settings
from support_desk_agent.observability import get_logger


def deploy_to_agent_engine(
    *,
    project_id: str,
    location: str,
    staging_bucket: str,
    display_name: str,
) -> str:
    """Package and deploy the ADK application to managed Vertex AI Agent Engine."""
    logger = get_logger("support_desk.deploy")
    vertexai.init(
        project=project_id,
        location=location,
        staging_bucket=staging_bucket,
    )

    adk_app = AdkApp(
        app=adk_app_definition,
        enable_tracing=True,
    )
    remote_agent = agent_engines.create(
        agent_engine=adk_app,
        display_name=display_name,
        requirements=[
            "google-adk>=1.18.0",
            "google-genai>=1.40.0",
            "pydantic>=2.9.0",
            "structlog>=24.4.0",
            "opentelemetry-api>=1.28.0",
            "opentelemetry-sdk>=1.28.0",
            "opentelemetry-exporter-gcp-trace>=1.8.0",
            "google-cloud-logging>=3.11.0",
            "google-cloud-secret-manager>=2.21.0",
            "google-cloud-dlp>=3.25.0",
        ],
        extra_packages=["./support_desk_agent"],
        env_vars={
            "GOOGLE_GENAI_USE_VERTEXAI": "True",
            "GOOGLE_CLOUD_LOCATION": os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
            "TRACE_TO_CLOUD": "true",
            "ENABLE_CLOUD_LOGGING": "true",
            "ENABLE_CLOUD_DLP": "true",
            "USE_SECRET_MANAGER": "true",
            "GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY": "true",
        },
    )
    resource_name = remote_agent.resource_name
    logger.info(
        "agent_engine_deployed",
        resource_name=resource_name,
        display_name=display_name,
        location=location,
    )
    return resource_name


def main() -> None:
    cfg = get_settings()
    parser = argparse.ArgumentParser(description="Deploy Support Desk Agent to Vertex AI Agent Engine.")
    parser.add_argument("--project", default=cfg.project_id, required=not cfg.project_id)
    parser.add_argument("--location", default=cfg.agent_engine_location)
    parser.add_argument("--staging-bucket", required=True, help="GCS bucket URI (gs://...)")
    parser.add_argument("--display-name", default="northstar-enterprise-support-desk")
    args = parser.parse_args()
    deploy_to_agent_engine(
        project_id=args.project,
        location=args.location,
        staging_bucket=args.staging_bucket,
        display_name=args.display_name,
    )


if __name__ == "__main__":
    main()
