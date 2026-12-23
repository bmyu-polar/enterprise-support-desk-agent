FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    TRACE_TO_CLOUD=true \
    ENABLE_CLOUD_LOGGING=true

WORKDIR /app

COPY pyproject.toml README.md ./
COPY support_desk_agent ./support_desk_agent

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["uvicorn", "support_desk_agent.runtime:create_fastapi_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
