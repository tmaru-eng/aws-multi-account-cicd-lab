variable "settings" {
  type = object({
    tools               = string
    dev                 = string
    staging             = string
    prod                = string
    region              = string
    repositories        = object({ infra = string, app = string })
    connection          = string
    artifact_encryption = optional(string, "aws-managed")
  })
  validation {
    condition     = contains(["aws-managed", "customer-managed"], var.settings.artifact_encryption)
    error_message = "artifact_encryption must be aws-managed or customer-managed."
  }
  validation {
    condition     = length(distinct([var.settings.tools, var.settings.dev, var.settings.staging, var.settings.prod])) == 4
    error_message = "Use four distinct accounts."
  }
}

variable "enable_app_pipeline" {
  type        = bool
  default     = true
  description = "Create the app pipeline after its foundation has been deployed to all three accounts."
}
