# Rules

Every rule runs on the network before the change and after it. A finding that was there before the change is
listed, but it never fails the check. When the plan does not say enough to decide, the report lists the place
under "Could not be checked".

The texts below are real output for the example in `examples/rules/<rule>/bad`. The folder `good` next to it
holds the corrected version. All prices are for eu-central-1.

| Rule | Severity | Looks at |
|---|---|---|
| [PF001](#pf001) | medium | NAT gateway, VPC endpoint, route table |
| [PF002](#pf002) | medium | NAT gateway, subnet |
| [PF003](#pf003) | high | CIDR ranges, VPC peering, transit gateway |
| [PF004](#pf004) | high | Public and private subnet, route table, internet gateway |
| [PF005](#pf005) | high | Security group |
| [PF006](#pf006) | low | Network ACL |
| [PF007](#pf007) | medium | CIDR ranges, subnet |
| [PF008](#pf008) | low | Tags of all paid resources |
| [PF009](#pf009) | medium | VPC peering, transit gateway, route table |
| [PF010](#pf010) | low | Public IPv4 address |

## PF001

S3 or DynamoDB traffic goes through a paid NAT gateway.

> aws_route_table.private sends traffic for S3 and DynamoDB through a NAT gateway, because aws_vpc.main has no
> gateway endpoint for S3 and DynamoDB. Every GB costs $0.052 in NAT processing, so 1,000 GB a month is $52.00. A
> gateway endpoint has no charge. Add an aws_vpc_endpoint of type Gateway for S3 and DynamoDB and list
> aws_route_table.private in route_table_ids.

Not seen: whether the servers use S3 or DynamoDB at all. The plan cannot say that. If they never do, write an
exception.

Source: [Gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html)

## PF002

A subnet uses a NAT gateway in another zone.

> aws_nat_gateway.a is in eu-central-1a, but aws_subnet.private[1] in eu-central-1b uses it. Traffic between zones
> costs $0.01 per GB on each side, so 1,000 GB a month adds $20.00. When eu-central-1a fails, that subnet loses the
> internet too. Put a NAT gateway and a route table in every zone. One more NAT gateway with its address costs
> $41.61 a month, so on cost alone it pays off above 2,081 GB a month per zone.

One NAT gateway for all zones is a normal choice for a test environment. That is why this rule is medium and does
not fail the check with the default settings.

Source: [NAT gateway basics](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateway-basics.html)

## PF003

Connected VPCs have overlapping ranges.

> aws_ec2_transit_gateway_vpc_attachment.shared connects aws_vpc.office (10.20.64.0/18) and aws_vpc.shared
> (10.20.0.0/16), and these ranges overlap. The transit gateway accepts both, but it does not learn the routes of
> the second one, so part of the traffic goes nowhere. The overlap has no charge of its own. The cost comes later,
> because a VPC keeps its first range for life and moving means building a new one. Give aws_vpc.shared a range that
> no connected network uses before anything runs in it.

Not seen: ranges of a VPC that is not in the plan, IPv6 ranges and networks behind a VPN.

Sources: [VPC peering basics](https://docs.aws.amazon.com/vpc/latest/peering/vpc-peering-basics.html),
[transit gateway attachments](https://docs.aws.amazon.com/vpc/latest/tgw/tgw-vpc-attachments.html),
[VPC CIDR blocks](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-cidr-blocks.html)

## PF004

A private subnet has a route to the internet gateway.

> aws_subnet.db is called private, but aws_route_table.db sends ::/0 to an internet gateway, which makes it a
> public subnet. A server that gets a public address here can be reached from outside. The route has no charge. Use
> an aws_egress_only_internet_gateway as the target, which lets traffic out and not in, or rename the subnet if it is
> meant to be public.

The rule goes by the name: the word "private" in the Terraform name or in the Name tag. A subnet with another
name is not judged.

Source: [Subnets](https://docs.aws.amazon.com/vpc/latest/userguide/configure-subnets.html)

## PF005

SSH, remote desktop or a database port is open to the internet.

> aws_security_group.bastion opens port 22 (SSH) to everyone (0.0.0.0/0). It adds nothing to the bill, the cost is
> the risk: anyone on the internet can try to log in. For logins allow only your own range, or use Session Manager,
> which needs no open port.

The ports are 22, 3389, 1433, 1521, 3306, 5432, 6379 and 27017. The whole internet written in pieces, such as
0.0.0.0/1 and 128.0.0.0/1, counts too.

Source: [Security groups](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-security-groups.html)

## PF006

A network ACL filters nothing.

> Rule 100 of aws_network_acl.inline allows every protocol from every address, and no deny rule has a lower number.
> The list filters nothing, so the security groups are the only protection. A network ACL has no charge. Allow only
> the ports these subnets need, or delete the list and use the default one, which does the same.

Only incoming rules are read. The default network ACL of a VPC is left alone, because it always looks like this.

Source: [Network ACLs](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-network-acls.html)

## PF007

A subnet has almost no addresses left.

> aws_subnet.app (10.0.0.0/28) has 11 usable addresses, because AWS keeps 5 in every subnet. The resources in this
> plan need 9, which is 81% of them (a load balancer counts as 8). When a subnet is full, nothing new starts in it. A
> private address has no charge, but the range of a subnet cannot be changed later. Use a larger range now, for
> example a /24 with 251 usable addresses.

Counted: servers, NAT gateways, network interfaces, interface endpoints, transit gateway attachments, load
balancers and the largest size of auto scaling groups. Not seen: Lambda, ECS, EKS and databases.

Sources: [subnet sizes](https://docs.aws.amazon.com/vpc/latest/userguide/subnet-sizing.html),
[subnets of a load balancer](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/application-load-balancers.html)

## PF008

Paid resources have no cost tag.

> 2 resources that cost money have no CostCenter tag: aws_ebs_volume.untagged and aws_ebs_volume.wrong_tag. Together
> they cost $14.28 a month without traffic, and the bill cannot show who spends it. Set CostCenter in default_tags of
> the AWS provider, which covers every resource at once, and activate the tag in the billing console.

`cost_tag` in the settings changes the name of the tag. An empty text turns the rule off.

Source: [Cost allocation tags](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/cost-alloc-tags.html)

## PF009

A peering or a transit gateway attachment has no route.

> aws_ec2_transit_gateway_vpc_attachment.data costs $43.80 a month, but no route table of aws_vpc.data sends traffic
> to aws_ec2_transit_gateway.hub, so nothing can use it. Add an aws_route with transit_gateway_id as the target, or
> remove the attachment.

The rule asks if a route to the connection exists. It does not check if the range in that route is the right one.

Source: [Routes for a peering connection](https://docs.aws.amazon.com/vpc/latest/peering/vpc-peering-routing.html)

## PF010

A public IPv4 address is paid for and not used.

> Nothing in this plan uses aws_eip.old. A public IPv4 address costs $3.65 a month, in use or not. Attach it to
> something or delete the resource.

Not seen: an address that something outside this plan uses.

Source: [Prices of a VPC](https://aws.amazon.com/vpc/pricing/)
