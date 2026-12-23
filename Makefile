.PHONY: install lint test test-offline eval run-web deploy-agent-engine deploy-cloud-run tf-validate tf-plan

PROJECT_ID ?= $(GOOGLE_CLOUD_PROJECT)
REGION ?= us-central1
SERVICE_NAME ?= enterprise-support-desk-agent

install:
	uv sync --extra dev

lint:
	uv run ruff check support_desk_agent tests deployment

test-offline:
	python3 -m unittest discover -s tests -p "test_core_offline.py" -v

test:
	uv run pytest -v

eval:
	uv run adk eval support_desk_agent support_desk_agent/eval/support_desk.evalset.json \
		--config_file_path=support_desk_agent/eval/test_config.json

run-web:
	uv run adk web . --session_service_uri="sqlite+aiosqlite:///./.local_state/support_desk_sessions.db" --trace_to_cloud

deploy-agent-engine:
	uv run adk deploy agent_engine \
		--project="$(PROJECT_ID)" \
		--region="$(REGION)" \
		--staging_bucket="gs://$(PROJECT_ID)-support-desk-staging" \
		--display_name="northstar-enterprise-support-desk" \
		--trace_to_cloud \
		support_desk_agent

deploy-cloud-run:
	gcloud run deploy "$(SERVICE_NAME)" \
		--source . \
		--project="$(PROJECT_ID)" \
		--region="$(REGION)" \
		--no-allow-unauthenticated \
		--no-cpu-throttling \
		--set-env-vars="GOOGLE_GENAI_USE_VERTEXAI=True,GOOGLE_CLOUD_PROJECT=$(PROJECT_ID),GOOGLE_CLOUD_LOCATION=global,TRACE_TO_CLOUD=true,ENABLE_CLOUD_LOGGING=true,ENABLE_CLOUD_DLP=true,USE_SECRET_MANAGER=true" \
		--set-secrets="SESSION_SERVICE_URI=support-desk-session-db-url:latest"

tf-validate:
	terraform -chdir=deployment/terraform init -backend=false
	terraform -chdir=deployment/terraform fmt -check
	terraform -chdir=deployment/terraform validate

tf-plan:
	terraform -chdir=deployment/terraform plan -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)"
