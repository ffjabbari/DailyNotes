output "api_url_domain" {
  description = "The API's function URL domain, the origin of the CloudFront behavior /docs2/dailynotes/api/*"
  value       = replace(replace(aws_lambda_function_url.api.function_url, "https://", ""), "/", "")
}

output "origin_secret" {
  description = "Header value CloudFront sends to the API (X-Origin-Secret); never print it"
  value       = random_password.origin.result
  sensitive   = true
}

output "table_name" {
  value = aws_dynamodb_table.notes.name
}
