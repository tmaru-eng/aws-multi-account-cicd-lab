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
        for index, env in ["dev"] : one([
          for action in pipeline.stage[index + 2].action :
          action.role_arn == "arn:aws:iam::${var.settings[env]}:role/delivery-${kind}-${env}-${var.settings.region}" &&
          action.configuration["RoleArn"] == "arn:aws:iam::${var.settings[env]}:role/delivery-${kind}-cfn-${var.settings.region}"
          if action.name == "Publish"
        ])
      ]
    ]))
    error_message = "Customer-managed Dev Publish must use the Dev account and the configured region."
  }
}

run "foundation_first" {
  command = plan
  providers = {
    aws         = aws
    aws.tools   = aws.tools
    aws.dev     = aws.dev
    aws.staging = aws.staging
    aws.prod    = aws.prod
  }

  variables {
    enable_app_pipeline = false
  }

  assert {
    condition     = join(",", keys(aws_codepipeline.delivery)) == "infra"
    error_message = "The app pipeline must wait for the foundation."
  }
}

run "promotion_and_encryption" {
  command = plan
  providers = {
    aws         = aws
    aws.tools   = aws.tools
    aws.dev     = aws.dev
    aws.staging = aws.staging
    aws.prod    = aws.prod
  }

  assert {
    condition     = join(",", keys(aws_codepipeline.delivery)) == "app,infra"
    error_message = "Both source repositories must have a pipeline."
  }

  assert {
    condition = alltrue([
      for pipeline in values(aws_codepipeline.delivery) :
      [for stage in pipeline.stage : stage.name] == ["Source", "Build", "Dev", "Staging", "Prod"] &&
      tomap({ for action in pipeline.stage[2].action : action.name => tonumber(action.run_order) }) == tomap({ Publish = 1, Verify = 2 }) &&
      tomap({ for action in pipeline.stage[3].action : action.name => tonumber(action.run_order) }) == tomap({ Plan = 1, Publish = 2, Verify = 3 }) &&
      tomap({ for action in pipeline.stage[4].action : action.name => tonumber(action.run_order) }) == tomap({ Plan = 1, Approve = 2, Publish = 3, Verify = 4 }) &&
      one([for action in pipeline.stage[4].action : action.provider if action.name == "Approve"]) == "Manual" &&
      alltrue(flatten([
        for stage in slice(tolist(pipeline.stage), 2, 5) : [
          for action in stage.action : action.provider == "CodeBuild" &&
          jsondecode(action.configuration.EnvironmentVariables)[0].value == lower(stage.name) &&
          join(",", action.input_artifacts) == "Release" if contains(["Plan", "Publish", "Verify"], action.name)
        ]
      ])) &&
      length(one(pipeline.artifact_store).encryption_key) == 0
    ])
    error_message = "Dev and Staging must verify after publish, and Prod must wait for manual approval. The default uses the AWS-managed key."
  }
}
