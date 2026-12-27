# Peered VPCs with overlapping ranges.
resource "aws_vpc" "app" {
  cidr_block = "10.0.0.0/16"
}

resource "aws_vpc" "data" {
  cidr_block = "10.0.128.0/20"
}

resource "aws_vpc_peering_connection" "app_data" {
  vpc_id      = aws_vpc.app.id
  peer_vpc_id = aws_vpc.data.id
  auto_accept = true
}

# On the transit gateway only the second range of the VPC overlaps.
resource "aws_vpc" "shared" {
  cidr_block = "10.20.0.0/16"
}

resource "aws_vpc" "office" {
  cidr_block = "10.30.0.0/16"
}

resource "aws_vpc_ipv4_cidr_block_association" "office_extra" {
  vpc_id     = aws_vpc.office.id
  cidr_block = "10.20.64.0/18"
}

resource "aws_subnet" "shared" {
  vpc_id     = aws_vpc.shared.id
  cidr_block = "10.20.0.0/24"
}

resource "aws_subnet" "office" {
  vpc_id     = aws_vpc.office.id
  cidr_block = "10.30.0.0/24"
}

resource "aws_ec2_transit_gateway" "hub" {}

resource "aws_ec2_transit_gateway_vpc_attachment" "shared" {
  transit_gateway_id = aws_ec2_transit_gateway.hub.id
  vpc_id             = aws_vpc.shared.id
  subnet_ids         = [aws_subnet.shared.id]
}

resource "aws_ec2_transit_gateway_vpc_attachment" "office" {
  transit_gateway_id = aws_ec2_transit_gateway.hub.id
  vpc_id             = aws_vpc.office.id
  subnet_ids         = [aws_subnet.office.id]
}
