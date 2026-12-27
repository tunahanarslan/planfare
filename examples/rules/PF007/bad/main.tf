# A /28 has 16 addresses. AWS keeps 5, so 11 are left.
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}

resource "aws_subnet" "app" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.0.0.0/28"
  availability_zone = "eu-central-1a"
}

resource "aws_instance" "worker" {
  count         = 8
  ami           = "ami-00000000000000000"
  instance_type = "t3.micro"
  subnet_id     = aws_subnet.app.id
}

resource "aws_vpc_endpoint" "logs" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.eu-central-1.logs"
  vpc_endpoint_type = "Interface"
  subnet_ids        = [aws_subnet.app.id]
}

# A load balancer needs 8 free addresses. Four instances leave 7.
resource "aws_subnet" "edge" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = cidrsubnet("10.0.1.0/24", 4, count.index)
  availability_zone = ["eu-central-1a", "eu-central-1b"][count.index]
}

resource "aws_instance" "edge" {
  count         = 4
  ami           = "ami-00000000000000000"
  instance_type = "t3.micro"
  subnet_id     = aws_subnet.edge[0].id
}

resource "aws_lb" "edge" {
  name               = "edge"
  internal           = true
  load_balancer_type = "application"
  subnets            = aws_subnet.edge[*].id
}
