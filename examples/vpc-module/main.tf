# The most used VPC module from the Terraform registry, with one NAT gateway for three zones.
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.9.0"

  name = "shop"
  cidr = "10.0.0.0/16"

  azs             = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
  private_subnets = ["10.0.1.0/24", "10.0.2.0/24", "10.0.3.0/24"]
  public_subnets  = ["10.0.101.0/24", "10.0.102.0/24", "10.0.103.0/24"]

  enable_nat_gateway = true
  single_nat_gateway = true
}

# The subnet id comes out of the module.
resource "aws_instance" "app" {
  ami           = "ami-00000000000000000"
  instance_type = "t3.small"
  subnet_id     = module.vpc.private_subnets[0]
}
