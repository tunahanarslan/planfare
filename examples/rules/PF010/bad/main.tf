# Nothing uses these addresses. They cost the same as addresses that are in use.
resource "aws_eip" "old" {
  domain = "vpc"
}

resource "aws_eip" "spare" {
  count  = 2
  domain = "vpc"
}
