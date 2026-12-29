variable "aws_profile" {
  description = "AWS CLI profile for work2 (admin profile, for Terraform only)"
  type        = string
  default     = "website-deploy"
}

variable "registry_bucket" {
  description = "The DailyTasks registry bucket (output registry_bucket of the dailytasks stack). Set in terraform.tfvars."
  type        = string
}

variable "suite_bus_name" {
  description = "The daily-suite event bus (output suite_bus_name of the dailytasks stack)"
  type        = string
  default     = "daily-suite"
}

variable "results_bucket" {
  description = "The website's private bucket where the DailyTask runner writes runs (docs2/dailytasks/data/). Set in terraform.tfvars."
  type        = string
}

variable "notify_email" {
  description = "Where reminder emails go (set in terraform.tfvars, which is git-ignored)"
  type        = string
}
