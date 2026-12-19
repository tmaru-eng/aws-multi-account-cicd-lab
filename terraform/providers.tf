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
