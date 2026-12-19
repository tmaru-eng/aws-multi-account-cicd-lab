locals {
  cfg              = var.settings
  customer_managed = local.cfg.artifact_encryption == "customer-managed"
  accounts         = { dev = local.cfg.dev, staging = local.cfg.staging, prod = local.cfg.prod }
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
        for_each = stage.value == "dev" ? [] : [stage.value]
        content {
          name            = "Plan"
          category        = "Build"
          owner           = "AWS"
          provider        = "CodeBuild"
          version         = "1"
          run_order       = 1
          input_artifacts = ["Release"]
          configuration = {
            ProjectName = "delivery-${each.key}-publish"
            EnvironmentVariables = jsonencode([
              { name = "STAGE", value = action.value, type = "PLAINTEXT" },
              { name = "OPERATION", value = "plan", type = "PLAINTEXT" },
              { name = "EXECUTION_ID", value = "#{codepipeline.PipelineExecutionId}", type = "PLAINTEXT" },
            ])
          }
        }
      }
      dynamic "action" {
        for_each = stage.value == "prod" ? [1] : []
        content {
          name          = "Approve"
          category      = "Approval"
          owner         = "AWS"
          provider      = "Manual"
          version       = "1"
          run_order     = 2
          configuration = { CustomData = "Review staging and the Prod Plan logs for #{Git.CommitId}. Change set release-#{codepipeline.PipelineExecutionId}." }
        }
      }
      action {
        name            = "Publish"
        category        = local.customer_managed && stage.value == "dev" ? "Deploy" : "Build"
        owner           = "AWS"
        provider        = local.customer_managed && stage.value == "dev" ? "CloudFormation" : "CodeBuild"
        version         = "1"
        run_order       = index(["dev", "staging", "prod"], stage.value) + 1
        input_artifacts = ["Release"]
        role_arn        = local.customer_managed && stage.value == "dev" ? "arn:aws:iam::${local.accounts[stage.value]}:role/delivery-${each.key}-${stage.value}-${local.cfg.region}" : null
        configuration = local.customer_managed && stage.value == "dev" ? {
          ActionMode   = "CREATE_UPDATE"
          StackName    = "delivery-${each.key}"
          TemplatePath = "Release::release.json"
          RoleArn      = "arn:aws:iam::${local.accounts[stage.value]}:role/delivery-${each.key}-cfn-${local.cfg.region}"
          } : {
          ProjectName = "delivery-${each.key}-publish"
          EnvironmentVariables = jsonencode(concat(
            [{ name = "STAGE", value = stage.value, type = "PLAINTEXT" }],
            stage.value == "dev" ? [] : [
              { name = "OPERATION", value = "apply", type = "PLAINTEXT" },
              { name = "EXECUTION_ID", value = "#{codepipeline.PipelineExecutionId}", type = "PLAINTEXT" },
            ]
          ))
        }
      }
      dynamic "action" {
        for_each = [stage.value]
        content {
          name            = "Verify"
          category        = "Test"
          owner           = "AWS"
          provider        = "CodeBuild"
          version         = "1"
          run_order       = action.value == "dev" ? 2 : action.value == "staging" ? 3 : 4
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
