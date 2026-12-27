### planfare: the monthly cost falls by $3.65

The check passed.

| Resource | Change | USD a month | For |
|---|---|--:|---|
| `aws_eip.old` | deleted | -$3.65 | 1 public IPv4 address |
| **Total** | | **-$3.65** | $48.91 to $45.26 |

**PF002 (medium): A subnet uses a NAT gateway in another zone**

`aws_nat_gateway.main` is in eu-central-1a, but `aws_subnet.private_b` in eu-central-1b uses it. Traffic between zones costs $0.01 per GB on each side, so 1,000 GB a month adds $20.00. When eu-central-1a fails, that subnet loses the internet too. Put a NAT gateway and a route table in every zone. One more NAT gateway with its address costs $41.61 a month, so on cost alone it pays off above 2,081 GB a month per zone.

Accepted by an exception:

- PF005 `aws_vpc_security_group_ingress_rule.ssh` until 2027-01-31: Open until the VPN is ready | asked by @​ops

<details>
<summary>Already there before this change (1)</summary>

- PF010 Nothing in this plan uses `aws_eip.spare`. A public IPv4 address costs $3.65 a month, in use or not. Attach it to something or delete the resource.

</details>

Fixed by this change: PF010 `aws_eip.old`.

<sub>AWS on demand prices in USD without tax, read on 2026-12-27. A month has 730 hours. The total is without traffic.</sub>
