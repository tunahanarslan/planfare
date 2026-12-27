# One of every kind of resource that has a price, and a few that do not.
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}

resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.main.id
  cidr_block              = cidrsubnet(aws_vpc.main.cidr_block, 8, count.index)
  availability_zone       = ["eu-central-1a", "eu-central-1b"][count.index]
  map_public_ip_on_launch = true
}

resource "aws_eip" "nat" {
  domain = "vpc"
}

resource "aws_nat_gateway" "main" {
  subnet_id     = aws_subnet.public[0].id
  allocation_id = aws_eip.nat.id
}

# Internet facing in two zones: two public addresses.
resource "aws_lb" "web" {
  name               = "web"
  load_balancer_type = "application"
  subnets            = aws_subnet.public[*].id
}

resource "aws_lb" "internal" {
  name               = "internal"
  internal           = true
  load_balancer_type = "network"
  subnets            = [aws_subnet.public[0].id]
}

resource "aws_elb" "classic" {
  name     = "classic"
  internal = true
  subnets  = [aws_subnet.public[0].id]

  listener {
    instance_port     = 80
    instance_protocol = "http"
    lb_port           = 80
    lb_protocol       = "http"
  }
}

resource "aws_vpc_endpoint" "logs" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.eu-central-1.logs"
  vpc_endpoint_type = "Interface"
  subnet_ids        = aws_subnet.public[*].id
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id       = aws_vpc.main.id
  service_name = "com.amazonaws.eu-central-1.s3"
}

# The public address comes from the instance, the disk size is written down.
resource "aws_instance" "web" {
  ami                         = "ami-00000000000000000"
  instance_type               = "t3.medium"
  subnet_id                   = aws_subnet.public[0].id
  associate_public_ip_address = true

  root_block_device {
    volume_type = "gp3"
    volume_size = 30
  }
}

# The public address comes from the subnet, the disk size is not in the plan.
resource "aws_instance" "small" {
  ami           = "ami-00000000000000000"
  instance_type = "t4g.micro"
  subnet_id     = aws_subnet.public[1].id
}

resource "aws_instance" "not_in_table" {
  ami           = "ami-00000000000000000"
  instance_type = "x2iedn.32xlarge"
}

resource "aws_ebs_volume" "fast" {
  availability_zone = "eu-central-1a"
  type              = "gp3"
  size              = 200
  iops              = 5000
  throughput        = 250
}

resource "aws_ebs_volume" "default_type" {
  availability_zone = "eu-central-1a"
  size              = 10
}

resource "aws_db_instance" "shop" {
  identifier        = "shop"
  engine            = "postgres"
  instance_class    = "db.t4g.medium"
  allocated_storage = 100
  storage_type      = "gp3"
  multi_az          = true
  username          = "shop"
  password          = "not-a-real-password"
}

resource "aws_db_instance" "oracle" {
  identifier        = "legacy"
  engine            = "oracle-se2"
  instance_class    = "db.t3.medium"
  allocated_storage = 20
  username          = "legacy"
  password          = "not-a-real-password"
}

resource "aws_ec2_transit_gateway" "hub" {}

resource "aws_ec2_transit_gateway_vpc_attachment" "main" {
  transit_gateway_id = aws_ec2_transit_gateway.hub.id
  vpc_id             = aws_vpc.main.id
  subnet_ids         = [aws_subnet.public[0].id]
}

resource "aws_kms_key" "main" {}
