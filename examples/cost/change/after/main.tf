# One NAT gateway less, a larger server, a newer disk type, and a load balancer that must be replaced.
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}

resource "aws_subnet" "public" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = cidrsubnet(aws_vpc.main.cidr_block, 8, count.index)
  availability_zone = ["eu-central-1a", "eu-central-1b"][count.index]
}

resource "aws_eip" "nat" {
  count  = 1
  domain = "vpc"
}

resource "aws_nat_gateway" "main" {
  count         = 1
  subnet_id     = aws_subnet.public[count.index].id
  allocation_id = aws_eip.nat[count.index].id
}

resource "aws_instance" "app" {
  ami           = "ami-12345678"
  instance_type = "t3.large"
  subnet_id     = aws_subnet.public[0].id
}

resource "aws_ebs_volume" "data" {
  availability_zone = "eu-central-1a"
  type              = "gp3"
  size              = 100
}

resource "aws_lb" "web" {
  name     = "web"
  internal = false
  subnets  = aws_subnet.public[*].id
}
