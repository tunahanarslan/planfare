### planfare: the monthly cost rises by $398.10

**The check failed.**

- The monthly cost rises by $398.10, and the limit is $100.00.

| Resource | Change | USD a month | For |
|---|---|--:|---|
| `aws_db_instance.shop` | new | +$136.17 | db.t4g.medium postgres hours in two zones, 100 GB gp3 storage |
| `aws_ec2_transit_gateway_vpc_attachment.main` | new | +$43.80 | transit gateway attachment hours |
| `aws_instance.web` | new | +$41.55 | t3.medium Linux hours, 30 GB gp3 disk, 1 public IPv4 address |
| `aws_nat_gateway.main` | new | +$37.96 | NAT gateway hours |
| `aws_ebs_volume.fast` | new | +$36.99 | 200 GB gp3 disk, 2000 extra IOPS, 125 MiB/s extra throughput |
| `aws_lb.web` | new | +$27.01 | application load balancer hours, 2 public IPv4 addresses |
| `aws_elb.classic` | new | +$21.90 | classic load balancer hours |
| `aws_lb.internal` | new | +$19.71 | network load balancer hours |
| `aws_vpc_endpoint.logs` | new | +$17.52 | 2 endpoint zones |
| `aws_instance.small` | new | +$10.66 | t4g.micro Linux hours, 1 public IPv4 address; the size of the root disk is not in the plan |
| `aws_eip.nat` | new | +$3.65 | 1 public IPv4 address |
| `aws_ebs_volume.default_type` | new | +$1.19 | 10 GB gp2 disk |
| **Total** | | **+$398.10** | $0.00 to $398.10 |

<details>
<summary>Price depends on use, not in the total (6)</summary>

- `aws_ec2_transit_gateway_vpc_attachment.main`: $0.02 per GB
- `aws_nat_gateway.main`: $0.052 per GB
- `aws_lb.web`: $0.008 per capacity unit hour
- `aws_elb.classic`: $0.008 per GB
- `aws_lb.internal`: $0.006 per capacity unit hour
- `aws_vpc_endpoint.logs`: $0.01 per GB

</details>

<details>
<summary>No price in the table, not in the total (3)</summary>

- `aws_db_instance.oracle`: the database engine oracle-se2 is not in the price table
- `aws_instance.not_in_table`: the price table has no row for ec2.linux.x2iedn.32xlarge.hour
- `aws_kms_key.main`: aws\_kms\_key is not in the price table

</details>

**PF009 (medium): A peering or a transit gateway attachment has no route**

`aws_ec2_transit_gateway_vpc_attachment.main` costs $43.80 a month, but no route table of `aws_vpc.main` sends traffic to `aws_ec2_transit_gateway.hub`, so nothing can use it. Add an aws\_route with transit\_gateway\_id as the target, or remove the attachment.

<sub>AWS on demand prices in USD without tax, read on 2026-12-27. A month has 730 hours. The total is with the traffic from the settings.</sub>
