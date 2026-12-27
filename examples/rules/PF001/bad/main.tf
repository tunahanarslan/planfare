# The private subnet reaches the internet through a NAT gateway. There is no gateway endpoint in the first VPC.
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}

resource "aws_subnet" "public" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.0.0.0/24"
  availability_zone = "eu-central-1a"
}

resource "aws_subnet" "private" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.0.1.0/24"
  availability_zone = "eu-central-1a"
}

resource "aws_eip" "nat" {
  domain = "vpc"
}

resource "aws_nat_gateway" "main" {
  subnet_id     = aws_subnet.public.id
  allocation_id = aws_eip.nat.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.main.id
  }
}

resource "aws_route_table_association" "private" {
  subnet_id      = aws_subnet.private.id
  route_table_id = aws_route_table.private.id
}

# The second VPC has an S3 endpoint, but it is attached to the public route table only.
resource "aws_vpc" "second" {
  cidr_block = "10.1.0.0/16"
}

resource "aws_subnet" "second_public" {
  vpc_id            = aws_vpc.second.id
  cidr_block        = "10.1.0.0/24"
  availability_zone = "eu-central-1a"
}

resource "aws_nat_gateway" "second" {
  subnet_id     = aws_subnet.second_public.id
  allocation_id = aws_eip.second.id
}

resource "aws_eip" "second" {
  domain = "vpc"
}

resource "aws_route_table" "second_public" {
  vpc_id = aws_vpc.second.id
}

resource "aws_route_table" "second_private" {
  vpc_id = aws_vpc.second.id
}

resource "aws_route" "second_private_nat" {
  route_table_id         = aws_route_table.second_private.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.second.id
}

resource "aws_vpc_endpoint" "second_s3" {
  vpc_id          = aws_vpc.second.id
  service_name    = "com.amazonaws.eu-central-1.s3"
  route_table_ids = [aws_route_table.second_public.id]
}

resource "aws_vpc_endpoint" "second_dynamodb" {
  vpc_id          = aws_vpc.second.id
  service_name    = "com.amazonaws.eu-central-1.dynamodb"
  route_table_ids = [aws_route_table.second_public.id, aws_route_table.second_private.id]
}
