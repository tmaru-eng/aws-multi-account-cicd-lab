# Provider aliases are all mocked; each run only plans and uses the shared test input.
mock_provider "aws" {}

mock_provider "aws" {
  alias           = "tools"
  override_during = plan

  override_resource {
    target = aws_cloudformation_stack.tools["infra"]
    values = {
      outputs = {
        ArtifactBucket = "synthetic-unit-test-infra-bucket"
        RoleArn        = "arn:aws:iam::901000000001:role/synthetic-infra-pipeline"
        KeyArn         = "arn:aws:kms:eu-west-1:901000000001:key/00000000-0000-0000-0000-000000000020"
      }
    }
  }

  override_resource {
    target = aws_cloudformation_stack.tools["app"]
    values = {
      outputs = {
        ArtifactBucket = "synthetic-unit-test-app-bucket"
        RoleArn        = "arn:aws:iam::901000000001:role/synthetic-app-pipeline"
        KeyArn         = "arn:aws:kms:eu-west-1:901000000001:key/00000000-0000-0000-0000-000000000021"
      }
    }
  }
}

mock_provider "aws" {
  alias = "dev"
}

mock_provider "aws" {
  alias = "staging"
}

mock_provider "aws" {
  alias = "prod"
}

run "aws_managed_default_parameter_contract" {
  command = plan
  providers = {
    aws         = aws
    aws.tools   = aws.tools
    aws.dev     = aws.dev
    aws.staging = aws.staging
    aws.prod    = aws.prod
  }

  assert {
    condition = toset(keys(aws_cloudformation_stack.tools)) == toset(["infra", "app"]) && alltrue([
      for kind, stack in aws_cloudformation_stack.tools :
      stack.parameters["Kind"] == kind &&
      stack.parameters["ConnectionArn"] == var.settings.connection &&
      stack.parameters["ArtifactEncryption"] == "aws-managed" &&
      stack.parameters["DevAccount"] == var.settings.dev &&
      stack.parameters["StagingAccount"] == var.settings.staging &&
      stack.parameters["ProdAccount"] == var.settings.prod
    ])
    error_message = "Tools template parameters must take the selected account IDs, connection and encryption mode from the fixture."
  }

  assert {
    condition = alltrue([
      for stacks in [aws_cloudformation_stack.dev, aws_cloudformation_stack.staging, aws_cloudformation_stack.prod] :
      toset(keys(stacks)) == toset(["infra", "app"])
      ]) && alltrue(flatten([
        for stage, stacks in {
          dev = aws_cloudformation_stack.dev, staging = aws_cloudformation_stack.staging, prod = aws_cloudformation_stack.prod
          } : [
          for kind, stack in stacks : (
            stack.parameters["Kind"] == kind &&
            stack.parameters["Environment"] == stage &&
            stack.parameters["ToolsAccount"] == var.settings.tools &&
            stack.parameters["KeyArn"] == "aws-managed"
          )
        ]
    ]))
    error_message = "Target template parameters must preserve stage, kind, Tools account and key mapping."
  }

  assert {
    condition = toset(keys(aws_codepipeline.delivery)) == toset(["infra", "app"]) && alltrue([
      for kind, pipeline in aws_codepipeline.delivery : (
        pipeline.name == "delivery-${kind}" &&
        pipeline.role_arn == aws_cloudformation_stack.tools[kind].outputs["RoleArn"] &&
        one(pipeline.artifact_store).location == aws_cloudformation_stack.tools[kind].outputs["ArtifactBucket"] &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["ConnectionArn"] == var.settings.connection &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["FullRepositoryId"] == var.settings.repositories[kind] &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["BranchName"] == "main" &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["DetectChanges"] == "true" &&
        length(one(pipeline.artifact_store).encryption_key) == 0
      )
    ])
    error_message = "Both pipelines must use the expected source settings and key mode."
  }
}

run "customer_managed_parameter_contract" {
  command = plan
  providers = {
    aws         = aws
    aws.tools   = aws.tools
    aws.dev     = aws.dev
    aws.staging = aws.staging
    aws.prod    = aws.prod
  }

  variables {
    settings = merge(var.settings, { artifact_encryption = "customer-managed" })
  }

  assert {
    condition = toset(keys(aws_cloudformation_stack.tools)) == toset(["infra", "app"]) && alltrue([
      for kind, stack in aws_cloudformation_stack.tools :
      stack.parameters["Kind"] == kind &&
      stack.parameters["ConnectionArn"] == var.settings.connection &&
      stack.parameters["ArtifactEncryption"] == "customer-managed" &&
      stack.parameters["DevAccount"] == var.settings.dev &&
      stack.parameters["StagingAccount"] == var.settings.staging &&
      stack.parameters["ProdAccount"] == var.settings.prod
    ])
    error_message = "Tools template parameters must take the selected account IDs, connection and encryption mode from the fixture."
  }

  assert {
    condition = alltrue([
      for stacks in [aws_cloudformation_stack.dev, aws_cloudformation_stack.staging, aws_cloudformation_stack.prod] :
      toset(keys(stacks)) == toset(["infra", "app"])
      ]) && alltrue(flatten([
        for stage, stacks in {
          dev = aws_cloudformation_stack.dev, staging = aws_cloudformation_stack.staging, prod = aws_cloudformation_stack.prod
          } : [
          for kind, stack in stacks : (
            stack.parameters["Kind"] == kind &&
            stack.parameters["Environment"] == stage &&
            stack.parameters["ToolsAccount"] == var.settings.tools &&
            stack.parameters["KeyArn"] == aws_cloudformation_stack.tools[kind].outputs["KeyArn"]
          )
        ]
    ]))
    error_message = "Target template parameters must preserve stage, kind, Tools account and key mapping."
  }

  assert {
    condition = toset(keys(aws_codepipeline.delivery)) == toset(["infra", "app"]) && alltrue([
      for kind, pipeline in aws_codepipeline.delivery : (
        pipeline.name == "delivery-${kind}" &&
        pipeline.role_arn == aws_cloudformation_stack.tools[kind].outputs["RoleArn"] &&
        one(pipeline.artifact_store).location == aws_cloudformation_stack.tools[kind].outputs["ArtifactBucket"] &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["ConnectionArn"] == var.settings.connection &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["FullRepositoryId"] == var.settings.repositories[kind] &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["BranchName"] == "main" &&
        one([for action in pipeline.stage[0].action : action.configuration if action.name == "GitHub"])["DetectChanges"] == "true" &&
        length(one(pipeline.artifact_store).encryption_key) == 1 &&
        one(one(pipeline.artifact_store).encryption_key).id == aws_cloudformation_stack.tools[kind].outputs["KeyArn"]
      )
    ])
    error_message = "Both pipelines must use the expected source settings and key mode."
  }

  assert {
    condition = alltrue(flatten([
      for kind, pipeline in aws_codepipeline.delivery : [
        for index, env in ["dev", "staging", "prod"] : one([
          for action in pipeline.stage[index + 2].action :
          action.role_arn == "arn:aws:iam::${var.settings[env]}:role/delivery-${kind}-${env}-${var.settings.region}" &&
          action.configuration["RoleArn"] == "arn:aws:iam::${var.settings[env]}:role/delivery-${kind}-cfn-${var.settings.region}"
          if action.name == "Publish"
        ])
      ]
    ]))
    error_message = "Each customer-key Publish action must receive its own target account and the configured region."
  }
}
