variable "project_id" {
  type        = string
  description = "Target Google Cloud project ID."
}

variable "region" {
  type        = string
  description = "Primary GCP region for Cloud Run, Artifact Registry, and Agent Engine."
  default     = "us-central1"
}

variable "model_location" {
  type        = string
  description = "Vertex AI model endpoint location (use global for Gemini 3 models)."
  default     = "global"
}

variable "service_name" {
  type        = string
  description = "Cloud Run service name."
  default     = "enterprise-support-desk-agent"
}

variable "artifact_repo_id" {
  type        = string
  description = "Artifact Registry Docker repository ID."
  default     = "support-desk-agents"
}

variable "container_image" {
  type        = string
  description = "Fully qualified Artifact Registry container image URI."
}

variable "fast_model" {
  type        = string
  description = "Low-latency Gemini model ID for coordinator, lookup, critic, and formatting."
  default     = "gemini-3.8-flash"
}

variable "reasoning_model" {
  type        = string
  description = "High-capability Gemini model ID for resolution synthesis."
  default     = "gemini-3.1-pro-preview"
}

variable "session_db_url_secret_id" {
  type        = string
  description = "Secret Manager ID holding the persistent session database connection URI."
  default     = "support-desk-session-db-url"
}

variable "refund_signing_secret_id" {
  type        = string
  description = "Secret Manager ID holding the synthetic refund audit signing secret."
  default     = "support-desk-refund-signing-key"
}
