# planfare

planfare reads a Terraform plan and shows two things in code review: how the monthly AWS cost changes, and which
network mistakes the change contains. The plan never leaves your CI. There is no account and no API key, and the
price table is a file in this repository.

This is a personal project. Nothing was deployed to AWS to build it. The example plans come from the real AWS
provider with fake keys.

## Use it in a pull request

```yaml
permissions:
  contents: read
  pull-requests: write

steps:
  # Your own steps come first: checkout, credentials, terraform init.
  - run: |
      terraform plan -out=plan.tfplan
      terraform show -json plan.tfplan > plan.json
  - uses: tunahanarslan/planfare@v0.1.0
    with:
      plan: plan.json
```

planfare writes one comment and updates it on every push. A pull request from a fork has a read only token, so there
the report goes to the job summary. The runner needs Python 3.11 or newer.

On your own computer: `uv run planfare plan.json`. The exit code is 0 when the check passes, 1 when it fails and 2
when the input or the settings are wrong. `--sarif`, `--json` and `--markdown` write the result to a file.

## Settings

`planfare.toml`, optional:

```toml
[budget]
max_monthly_increase = 50

[findings]
fail_on = "high" # low, medium, high or never
cost_tag = "CostCenter"

[traffic] # GB a month, because a plan cannot know it
"aws_nat_gateway.main" = 200
```

`planfare-exceptions.toml`, optional. A reason and an end date are required. After that day the exception stops
working.

```toml
[[exception]]
rule = "PF005"
resource = "aws_security_group.bastion"
reason = "The office has no fixed address until the move."
expires = 2027-03-31

[[exception]]
rule = "budget"
max_monthly_increase = 120
reason = "Load test in January."
expires = 2027-01-31
```

## Rules

Only a finding that the change adds can fail the check. [docs/rules.md](docs/rules.md) shows a real text for each rule.

| Rule | Severity | Finds |
|---|---|---|
| PF001 | medium | S3 or DynamoDB traffic that goes through a paid NAT gateway |
| PF002 | medium | A subnet that uses a NAT gateway in another zone |
| PF003 | high | Overlapping ranges in a peering or a transit gateway |
| PF004 | high | A private subnet with a route to the internet gateway |
| PF005 | high | SSH, remote desktop or a database port open to the internet |
| PF006 | low | A network ACL that filters nothing |
| PF007 | medium | A subnet with almost no addresses left |
| PF008 | low | Paid resources without a cost tag |
| PF009 | medium | A peering or a transit gateway attachment without a route |
| PF010 | low | A public IPv4 address that nothing uses |

## Prices

The table has 258 prices (86 for each of 3 regions): us-east-1, eu-central-1 and eu-west-1. They were read on 2026-12-27
from the public AWS price list, and every row holds the address of its file. It covers NAT gateways, public IPv4
addresses, load balancers, interface endpoints, transit gateway attachments, EBS disks and some EC2 and RDS sizes. A
resource without a price is listed as such and never counts as free.

## Limits

- On demand prices only. Savings Plans, reserved instances and private discounts are not included.
- Every EC2 price is for Linux, because a plan does not name the operating system.
- Traffic is not in the total unless you write an amount in the settings.
- When a VPC id comes from a local value, the only VPC of that module is taken. The plan does not say it.
- Comments work on GitHub only.

## Tests

```
uv run pytest
uv run python tools/break_rules.py --all
```

Every rule has a wrong and a correct Terraform example in `examples/rules`. The second command breaks the code in one
place at a time and checks that a test fails: 406 of 420 changes were noticed, and the other 14 cannot change a result.
The tool lists the reason for each of them.
