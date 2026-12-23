terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.10"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  required_apis = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
  ])

  agent_sa_roles = toset([
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/dlp.user",
    "roles/logging.logWriter",
    "roles/secretmanager.secretAccessor",
    "roles/storage.objectUser",
  ])
}

resource "google_project_service" "apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_service_account" "agent_runtime" {
  account_id   = "support-desk-agent-sa"
  display_name = "Enterprise Support Desk Agent Runtime SA"
  description  = "Least-privilege service account for the synthetic Enterprise Support Desk ADK service."
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "agent_runtime_roles" {
  for_each = local.agent_sa_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_artifact_registry_repository" "agent_images" {
  location      = var.region
  repository_id = var.artifact_repo_id
  description   = "Container images for the Enterprise Support Desk ADK agent."
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

resource "google_storage_bucket" "staging_and_evals" {
  name                        = "${var.project_id}-support-desk-staging"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = false

  versioning {
    enabled = true
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "session_db_url" {
  secret_id = var.session_db_url_secret_id

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "session_db_accessor" {
  secret_id = google_secret_manager_secret.session_db_url.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_secret_manager_secret" "refund_signing_key" {
  secret_id = var.refund_signing_secret_id

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "refund_signing_accessor" {
  secret_id = google_secret_manager_secret.refund_signing_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

# Authenticated Cloud Run service (never grants allUsers) with cpu_idle = false
# so background async memory consolidation tasks finish reliably.
resource "google_cloud_run_v2_service" "support_desk" {
  name                = var.service_name
  location            = var.region
  deletion_protection = false

  template {
    service_account = google_service_account.agent_runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.container_image

      resources {
        limits = {
          cpu    = "2"
          memory = "1Gi"
        }
        cpu_idle = false
      }

      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "True"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.model_location
      }
      env {
        name  = "AGENT_ENGINE_LOCATION"
        value = var.region
      }
      env {
        name  = "FAST_MODEL"
        value = var.fast_model
      }
      env {
        name  = "REASONING_MODEL"
        value = var.reasoning_model
      }
      env {
        name  = "TRACE_TO_CLOUD"
        value = "true"
      }
      env {
        name  = "ENABLE_CLOUD_LOGGING"
        value = "true"
      }
      env {
        name  = "ENABLE_CLOUD_DLP"
        value = "true"
      }
      env {
        name  = "USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name = "SESSION_SERVICE_URI"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_iam_member.agent_runtime_roles,
    google_secret_manager_secret_iam_member.session_db_accessor,
    google_secret_manager_secret_iam_member.refund_signing_accessor,
  ]
}
