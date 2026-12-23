output "cloud_run_service_uri" {
  description = "Authenticated HTTPS URI of the deployed Cloud Run service (access via gcloud run services proxy)."
  value       = google_cloud_run_v2_service.support_desk.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege runtime service account email."
  value       = google_service_account.agent_runtime.email
}

output "staging_bucket_url" {
  description = "GCS staging bucket URI for Agent Engine packaging and eval artifacts."
  value       = google_storage_bucket.staging_and_evals.url
}

output "session_db_secret_name" {
  description = "Secret Manager resource name for the session database connection URI."
  value       = google_secret_manager_secret.session_db_url.name
}
