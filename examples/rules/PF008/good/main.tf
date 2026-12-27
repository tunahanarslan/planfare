# The CostCenter tag comes from default_tags in the provider.
resource "aws_ebs_volume" "data" {
  availability_zone = "eu-central-1a"
  size              = 100
  type              = "gp3"
}
