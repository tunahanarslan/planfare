### planfare: the monthly cost falls by $1.65

The check passed.

| Resource | Change | USD a month | For |
|---|---|--:|---|
| `aws_nat_gateway.main[1]` | deleted | -$37.96 | NAT gateway hours |
| `aws_instance.app` | changed | +$35.04 | t3.medium Linux hours to t3.large Linux hours |
| `aws_lb.web` | replaced | +$7.30 | 2 public IPv4 addresses |
| `aws_eip.nat[1]` | deleted | -$3.65 | 1 public IPv4 address |
| `aws_ebs_volume.data` | changed | -$2.38 | 100 GB gp2 disk to 100 GB gp3 disk |
| **Total** | | **-$1.65** | $154.47 to $152.82 |

<details>
<summary>Price depends on use, not in the total (1)</summary>

- `aws_lb.web`: $0.008 per capacity unit hour

</details>

<sub>AWS on demand prices in USD without tax, read on 2026-12-27. A month has 730 hours. The total is without traffic.</sub>
