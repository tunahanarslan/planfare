### planfare: the monthly cost rises by $85.13

The check passed.

| Resource | Change | USD a month | For |
|---|---|--:|---|
| `module.vpc.aws_nat_gateway.this[0]` | new | +$63.96 | NAT gateway hours, 500 GB of traffic |
| `aws_instance.app` | new | +$17.52 | t3.small Linux hours; the size of the root disk is not in the plan |
| `module.vpc.aws_eip.nat[0]` | new | +$3.65 | 1 public IPv4 address |
| **Total** | | **+$85.13** | $0.00 to $85.13 |

**PF001 (medium): S3 or DynamoDB traffic goes through a paid NAT gateway**

`module.vpc.aws_route_table.private[0]` sends traffic for S3 and DynamoDB through a NAT gateway, because `module.vpc.aws_vpc.this[0]` has no gateway endpoint for S3 and DynamoDB. Every GB costs $0.052 in NAT processing, so 1,000 GB a month is $52.00. A gateway endpoint has no charge. Add an aws\_vpc\_endpoint of type Gateway for S3 and DynamoDB and list `module.vpc.aws_route_table.private[0]` in route\_table\_ids.

**PF002 (medium): A subnet uses a NAT gateway in another zone**

`module.vpc.aws_nat_gateway.this[0]` is in eu-central-1a, but `module.vpc.aws_subnet.private[1]` and `module.vpc.aws_subnet.private[2]` in eu-central-1b and eu-central-1c use it. Traffic between zones costs $0.01 per GB on each side, so 1,000 GB a month adds $20.00. When eu-central-1a fails, those subnets lose the internet too. Put a NAT gateway and a route table in every zone. One more NAT gateway with its address costs $41.61 a month, so on cost alone it pays off above 2,081 GB a month per zone.

<details>
<summary>Could not be checked (1)</summary>

- PF010 `module.vpc.aws_eip.nat[0]`: `module.vpc.aws_nat_gateway.this[0]` may use it, the plan does not say

</details>

<sub>AWS on demand prices in USD without tax, read on 2026-12-27. A month has 730 hours. The total is with the traffic from the settings.</sub>
