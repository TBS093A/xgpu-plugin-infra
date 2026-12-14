terraform {
  required_version = ">= 1.6"

  # The runner points the empty HTTP backend at the plugin's state API (TF_HTTP_* variables).
  backend "http" {}

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.80, < 7.0"
    }
  }
}

# AWS_REGION and the access keys come from the environment's cloud profile, injected by the runner.
provider "aws" {
  default_tags {
    tags = local.tags
  }
}
