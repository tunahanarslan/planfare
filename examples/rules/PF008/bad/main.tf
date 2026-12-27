# The provider sets no default tags here, and two of the three paid resources have no CostCenter tag.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.75.0"
    }
  }
}

provider "aws" {
  region                      = "eu-central-1"
  access_key                  = "mock"
  secret_key                  = "mock"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
}

resource "aws_ebs_volume" "untagged" {
  availability_zone = "eu-central-1a"
  size              = 100
  type              = "gp3"
}

resource "aws_ebs_volume" "wrong_tag" {
  availability_zone = "eu-central-1a"
  size              = 50
  type              = "gp3"
  tags              = { Name = "archive", CostCenter = "" }
}

resource "aws_ebs_volume" "tagged" {
  availability_zone = "eu-central-1a"
  size              = 50
  type              = "gp3"
  tags              = { CostCenter = "shop" }
}
