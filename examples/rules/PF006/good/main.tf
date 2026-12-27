resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}

# Only what the subnet needs.
resource "aws_network_acl" "narrow" {
  vpc_id = aws_vpc.main.id

  ingress {
    rule_no    = 100
    action     = "allow"
    protocol   = "tcp"
    cidr_block = "10.0.0.0/16"
    from_port  = 5432
    to_port    = 5432
  }
}

# A block list: the deny rule has the lower number, so it is read first.
resource "aws_network_acl" "block_list" {
  vpc_id = aws_vpc.main.id
}

resource "aws_network_acl_rule" "deny_first" {
  network_acl_id = aws_network_acl.block_list.id
  rule_number    = 50
  rule_action    = "deny"
  protocol       = "-1"
  cidr_block     = "203.0.113.0/24"
}

resource "aws_network_acl_rule" "then_allow" {
  network_acl_id = aws_network_acl.block_list.id
  rule_number    = 100
  rule_action    = "allow"
  protocol       = "-1"
  cidr_block     = "0.0.0.0/0"
}
