"""Runtime configuration, strategic model routing, and Secret Manager integration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional when python-dotenv is absent
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class SecretProvider:
    """Resolves application secrets via Google Cloud Secret Manager with env fallback.

    Secrets are never hardcoded in source files. When ``use_secret_manager`` is enabled
    and ``project_id`` is configured, secret payloads are fetched dynamically using
    Application Default Credentials (ADC) or the attached workload service account.
    """

    def __init__(self, project_id: str, use_secret_manager: bool = False) -> None:
        self._project_id = project_id
        self._use_secret_manager = use_secret_manager
        self._client: Any | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def get_secret(
        self,
        secret_name: str,
        *,
        env_fallback: str | None = None,
        version: str = "latest",
    ) -> str | None:
        """Fetch a secret payload from Secret Manager or fall back to an env variable.

        Args:
            secret_name: Short secret name in Secret Manager.
            env_fallback: Optional local environment variable name for dev fallback.
            version: Secret version identifier, defaults to ``latest``.

        Returns:
            Decoded secret value if available, otherwise ``None``.
        """
        if self._use_secret_manager and self._project_id and secret_name:
            resource_name = (
                f"projects/{self._project_id}/secrets/{secret_name}/versions/{version}"
            )
            client = self._get_client()
            response = client.access_secret_version(request={"name": resource_name})
            return response.payload.data.decode("utf-8").strip()

        if env_fallback:
            return os.getenv(env_fallback)
        return None


@dataclass(frozen=True)
class ModelRoutingConfig:
    """Config-driven model selection separating low-latency and reasoning workloads."""

    fast_model: str = "gemini-3.8-flash"
    reasoning_model: str = "gemini-3.1-pro-preview"


@dataclass(frozen=True)
class Settings:
    """Centralized settings for the Enterprise Support Desk agent."""

    app_name: str = "enterprise_support_desk"
    project_id: str = ""
    model_location: str = "global"
    agent_engine_location: str = "us-central1"
    agent_engine_id: str = ""
    use_vertex_ai: bool = True
    models: ModelRoutingConfig = field(default_factory=ModelRoutingConfig)
    session_service_uri: str = "sqlite+aiosqlite:///./.local_state/support_desk_sessions.db"
    trace_to_cloud: bool = False
    enable_cloud_logging: bool = False
    log_level: str = "INFO"
    enable_cloud_dlp: bool = False
    model_armor_template_id: str = ""
    use_secret_manager: bool = False
    refund_signing_secret_name: str = "support-desk-refund-signing-key"
    session_db_url_secret_name: str = "support-desk-session-db-url"
    auto_approve_refund_limit_usd: float = 25.0
    max_refund_limit_usd: float = 500.0

    def resolved_session_db_url(self, secret_provider: SecretProvider | None = None) -> str:
        """Return the persistent session DB URL, preferring Secret Manager when enabled."""
        provider = secret_provider or SecretProvider(
            project_id=self.project_id,
            use_secret_manager=self.use_secret_manager,
        )
        secret_url = provider.get_secret(
            self.session_db_url_secret_name,
            env_fallback="SESSION_SERVICE_URI",
        )
        return secret_url or self.session_service_uri


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load environment configuration once and return immutable Settings."""
    load_dotenv(override=False)
    return Settings(
        project_id=os.getenv("GOOGLE_CLOUD_PROJECT", ""),
        model_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
        agent_engine_location=os.getenv("AGENT_ENGINE_LOCATION", "us-central1"),
        agent_engine_id=os.getenv("AGENT_ENGINE_ID", ""),
        use_vertex_ai=_parse_bool(os.getenv("GOOGLE_GENAI_USE_VERTEXAI"), default=True),
        models=ModelRoutingConfig(
            fast_model=os.getenv("FAST_MODEL", "gemini-3.8-flash"),
            reasoning_model=os.getenv("REASONING_MODEL", "gemini-3.1-pro-preview"),
        ),
        session_service_uri=os.getenv(
            "SESSION_SERVICE_URI",
            "sqlite+aiosqlite:///./.local_state/support_desk_sessions.db",
        ),
        trace_to_cloud=_parse_bool(os.getenv("TRACE_TO_CLOUD"), default=False),
        enable_cloud_logging=_parse_bool(os.getenv("ENABLE_CLOUD_LOGGING"), default=False),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        enable_cloud_dlp=_parse_bool(os.getenv("ENABLE_CLOUD_DLP"), default=False),
        model_armor_template_id=os.getenv("MODEL_ARMOR_TEMPLATE_ID", ""),
        use_secret_manager=_parse_bool(os.getenv("USE_SECRET_MANAGER"), default=False),
        refund_signing_secret_name=os.getenv(
            "REFUND_SIGNING_SECRET_NAME",
            "support-desk-refund-signing-key",
        ),
        session_db_url_secret_name=os.getenv(
            "SESSION_DB_URL_SECRET_NAME",
            "support-desk-session-db-url",
        ),
        auto_approve_refund_limit_usd=float(
            os.getenv("AUTO_APPROVE_REFUND_LIMIT_USD", "25.0")
        ),
        max_refund_limit_usd=float(os.getenv("MAX_REFUND_LIMIT_USD", "500.0")),
    )
