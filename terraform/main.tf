terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}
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

locals {
  cfg              = var.settings
  customer_managed = local.cfg.artifact_encryption == "customer-managed"
  accounts         = { dev = local.cfg.dev, staging = local.cfg.staging, prod = local.cfg.prod }
}

provider "aws" {
  alias               = "tools"
  region              = local.cfg.region
  profile             = "delivery-tools"
  allowed_account_ids = [local.cfg.tools]
}

provider "aws" {
  alias               = "dev"
  region              = local.cfg.region
  profile             = "delivery-dev"
  allowed_account_ids = [local.cfg.dev]
}

provider "aws" {
  alias               = "staging"
  region              = local.cfg.region
  profile             = "delivery-staging"
  allowed_account_ids = [local.cfg.staging]
}

provider "aws" {
  alias               = "prod"
  region              = local.cfg.region
  profile             = "delivery-prod"
  allowed_account_ids = [local.cfg.prod]
}

resource "aws_cloudformation_stack" "tools" {
  for_each      = local.cfg.repositories
  provider      = aws.tools
  name          = "Delivery-${each.key}-Tools"
  capabilities  = ["CAPABILITY_NAMED_IAM"]
  template_body = file("${path.module}/../cloudformation/tools.yaml")
  parameters = {
    Kind               = each.key
    ConnectionArn      = local.cfg.connection
    ArtifactEncryption = local.cfg.artifact_encryption
    DevAccount         = local.cfg.dev
    StagingAccount     = local.cfg.staging
    ProdAccount        = local.cfg.prod
  }
}

resource "aws_cloudformation_stack" "dev" {
  for_each      = local.cfg.repositories
  provider      = aws.dev
  name          = "Delivery-${each.key}-Dev"
  capabilities  = ["CAPABILITY_NAMED_IAM"]
  template_body = file("${path.module}/../cloudformation/target.yaml")
  parameters = {
    Kind         = each.key
    Environment  = "dev"
    ToolsAccount = local.cfg.tools
    KeyArn       = local.customer_managed ? aws_cloudformation_stack.tools[each.key].outputs["KeyArn"] : "aws-managed"
  }
}

resource "aws_cloudformation_stack" "staging" {
  for_each      = local.cfg.repositories
  provider      = aws.staging
  name          = "Delivery-${each.key}-Staging"
  capabilities  = ["CAPABILITY_NAMED_IAM"]
  template_body = file("${path.module}/../cloudformation/target.yaml")
  parameters = {
    Kind         = each.key
    Environment  = "staging"
    ToolsAccount = local.cfg.tools
    KeyArn       = local.customer_managed ? aws_cloudformation_stack.tools[each.key].outputs["KeyArn"] : "aws-managed"
  }
}

resource "aws_cloudformation_stack" "prod" {
  for_each      = local.cfg.repositories
  provider      = aws.prod
  name          = "Delivery-${each.key}-Prod"
  capabilities  = ["CAPABILITY_NAMED_IAM"]
  template_body = file("${path.module}/../cloudformation/target.yaml")
  parameters = {
    Kind         = each.key
    Environment  = "prod"
    ToolsAccount = local.cfg.tools
    KeyArn       = local.customer_managed ? aws_cloudformation_stack.tools[each.key].outputs["KeyArn"] : "aws-managed"
  }
}

resource "aws_codepipeline" "delivery" {
  for_each = {
    for kind, repository in local.cfg.repositories : kind => repository
    if kind == "infra" || var.enable_app_pipeline
  }
  provider       = aws.tools
  depends_on     = [aws_cloudformation_stack.dev, aws_cloudformation_stack.staging, aws_cloudformation_stack.prod]
  name           = "delivery-${each.key}"
  pipeline_type  = "V2"
  execution_mode = "QUEUED"
  role_arn       = aws_cloudformation_stack.tools[each.key].outputs["RoleArn"]
  artifact_store {
    type     = "S3"
    location = aws_cloudformation_stack.tools[each.key].outputs["ArtifactBucket"]
    dynamic "encryption_key" {
      for_each = local.customer_managed ? [1] : []
      content {
        type = "KMS"
        id   = aws_cloudformation_stack.tools[each.key].outputs["KeyArn"]
      }
    }
  }
  stage {
    name = "Source"
    action {
      name             = "GitHub"
      category         = "Source"
      owner            = "AWS"
      provider         = "CodeStarSourceConnection"
      namespace        = "Git"
      version          = "1"
      output_artifacts = ["Src"]
      configuration = {
        ConnectionArn    = local.cfg.connection
        FullRepositoryId = each.value
        BranchName       = "main"
        DetectChanges    = "true"
      }
    }
  }
  stage {
    name = "Build"
    action {
      name             = "Package"
      category         = "Build"
      owner            = "AWS"
      provider         = "CodeBuild"
      version          = "1"
      input_artifacts  = ["Src"]
      output_artifacts = ["Release"]
      configuration    = { ProjectName = "delivery-${each.key}-build" }
    }
  }
  dynamic "stage" {
    for_each = ["dev", "staging", "prod"]
    content {
      name = title(stage.value)
      dynamic "action" {
        for_each = stage.value == "prod" ? [1] : []
        content {
          name          = "Approve"
          category      = "Approval"
          owner         = "AWS"
          provider      = "Manual"
          version       = "1"
          run_order     = 1
          configuration = { CustomData = "Verify staging for #{Git.CommitId} before approving production." }
        }
      }
      action {
        name            = "Publish"
        category        = local.customer_managed ? "Deploy" : "Build"
        owner           = "AWS"
        provider        = local.customer_managed ? "CloudFormation" : "CodeBuild"
        version         = "1"
        run_order       = stage.value == "prod" ? 2 : 1
        input_artifacts = ["Release"]
        role_arn        = local.customer_managed ? "arn:aws:iam::${local.accounts[stage.value]}:role/delivery-${each.key}-${stage.value}-${local.cfg.region}" : null
        configuration = local.customer_managed ? {
          ActionMode   = "CREATE_UPDATE"
          StackName    = "delivery-${each.key}"
          TemplatePath = "Release::release.json"
          RoleArn      = "arn:aws:iam::${local.accounts[stage.value]}:role/delivery-${each.key}-cfn-${local.cfg.region}"
          } : {
          ProjectName          = "delivery-${each.key}-publish"
          EnvironmentVariables = jsonencode([{ name = "STAGE", value = stage.value, type = "PLAINTEXT" }])
        }
      }
      dynamic "action" {
        for_each = stage.value == "prod" ? [] : [stage.value]
        content {
          name            = "Verify"
          category        = "Test"
          owner           = "AWS"
          provider        = "CodeBuild"
          version         = "1"
          run_order       = 2
          input_artifacts = ["Release"]
          configuration = {
            ProjectName          = "delivery-${each.key}-check"
            EnvironmentVariables = jsonencode([{ name = "STAGE", value = action.value, type = "PLAINTEXT" }])
          }
        }
      }
    }
  }
}
