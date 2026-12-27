from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from conftest import example, raw_plan

from planfare.cost import Cost, CostChange, compare
from planfare.plan import parse
from planfare.prices import PriceTable, load_table

TABLE = load_table()


def costs(name: str, usage: dict[str, int] | None = None) -> dict[str, CostChange]:
    amounts = {address: Decimal(amount) for address, amount in (usage or {}).items()}
    return {c.address: c for c in compare(example(name), TABLE, amounts.get)}


def after(name: str, address: str) -> Cost:
    cost = costs(name)[address].after
    assert cost is not None
    return cost


# Worked out by hand from the eu-central-1 prices, 730 hours a month.
BY_HAND = {
    "aws_nat_gateway.main": "37.96",  # 730 x 0.052
    "aws_eip.nat": "3.65",  # 730 x 0.005
    "aws_lb.web": "27.01",  # 730 x 0.027 + 2 addresses
    "aws_lb.internal": "19.71",  # 730 x 0.027
    "aws_elb.classic": "21.90",  # 730 x 0.030
    "aws_vpc_endpoint.logs": "17.52",  # 730 x 0.012 x 2 zones
    "aws_instance.web": "41.546",  # 730 x 0.048 + 30 x 0.0952 + 1 address
    "aws_instance.small": "10.658",  # 730 x 0.0096 + 1 address
    "aws_ebs_volume.fast": "36.99",  # 200 x 0.0952 + 2000 x 0.006 + 125 x 0.0476
    "aws_ebs_volume.default_type": "1.19",  # 10 x 0.119
    "aws_db_instance.shop": "136.17",  # 730 x 0.149 + 100 x 0.274
    "aws_ec2_transit_gateway_vpc_attachment.main": "43.80",  # 730 x 0.06
}


@pytest.mark.parametrize(("address", "monthly"), BY_HAND.items())
def test_monthly_cost_matches_the_sum_done_by_hand(address: str, monthly: str) -> None:
    assert costs("cost-create")[address].new == Decimal(monthly)


def test_total_is_the_sum_of_the_priced_resources() -> None:
    assert sum(c.delta for c in costs("cost-create").values()) == Decimal("398.104")


def test_resources_without_a_price_are_unknown_and_not_free() -> None:
    unknown = {c.address: c.unknown for c in costs("cost-create").values() if c.unknown}
    assert unknown == {
        "aws_db_instance.oracle": "the database engine oracle-se2 is not in the price table",
        "aws_instance.not_in_table": "the price table has no row for ec2.linux.x2iedn.32xlarge.hour",
        "aws_kms_key.main": "aws_kms_key is not in the price table",
    }


def test_gateway_endpoint_is_free() -> None:
    cost = after("cost-create", "aws_vpc_endpoint.s3")
    assert (cost.items, cost.traffic, cost.unknown) == ([], [], "")


def test_a_missing_disk_size_is_said() -> None:
    assert after("cost-create", "aws_instance.small").notes == ["the size of the root disk is not in the plan"]


def test_traffic_counts_only_when_the_usage_is_given() -> None:
    nat = after("cost-create", "aws_nat_gateway.main")
    assert [(t.unit, t.price.usd, t.amount) for t in nat.traffic] == [("GB", Decimal("0.052"), None)]
    with_usage = costs("cost-create", {"aws_nat_gateway.main": 500})["aws_nat_gateway.main"]
    assert with_usage.new == Decimal("63.96")  # 37.96 + 500 x 0.052


def test_change_of_existing_resources() -> None:
    found = costs("cost-change")
    assert (found["aws_nat_gateway.main[1]"].kind, found["aws_nat_gateway.main[1]"].delta) == (
        "delete",
        Decimal("-37.96"),
    )
    assert found["aws_eip.nat[1]"].delta == Decimal("-3.65")
    assert found["aws_instance.app"].delta == Decimal("35.04")  # 730 x (0.096 - 0.048)
    assert found["aws_ebs_volume.data"].delta == Decimal("-2.38")  # 100 x (0.0952 - 0.119)
    assert found["aws_lb.web"].delta == Decimal("7.30")  # the new one is public: 2 addresses
    assert found["aws_nat_gateway.main[0]"].delta == 0
    assert sum(c.delta for c in found.values()) == Decimal("-1.65")


def edited(name: str, address: str, after: dict[str, Any], **unknown: Any) -> dict[str, CostChange]:
    """The example with a few values of one resource replaced."""
    raw = json.loads(json.dumps(raw_plan(name)))
    for item in raw["resource_changes"]:
        if item["address"] == address:
            item["change"]["after"].update(after)
            for key in after:
                item["change"]["after_unknown"].pop(key, None)
            item["change"]["after_unknown"].update(unknown)
    return {c.address: c for c in compare(parse(raw), TABLE, lambda _: None)}


@pytest.mark.parametrize(
    ("address", "values", "reason"),
    [
        ("aws_nat_gateway.main", {"availability_mode": "regional"}, "billed per zone"),
        ("aws_nat_gateway.main", {"region": "ap-south-1"}, "no prices for ap-south-1"),
        ("aws_eip.nat", {"public_ipv4_pool": "ipv4pool-ec2-012345"}, "your own pool"),
        ("aws_lb.internal", {"load_balancer_type": "gateway"}, "type gateway"),
        ("aws_vpc_endpoint.logs", {"vpc_endpoint_type": "GatewayLoadBalancer"}, "type GatewayLoadBalancer"),
        ("aws_instance.web", {"tenancy": "dedicated"}, "shared tenancy"),
        ("aws_instance.web", {"instance_market_options": [{"market_type": "spot"}]}, "spot"),
        ("aws_instance.web", {"instance_type": None}, "instance type is not in the plan"),
        ("aws_ebs_volume.fast", {"type": "io2"}, "ebs.io2.gb_month"),
        ("aws_ebs_volume.fast", {"size": None}, "disk size"),
    ],
)
def test_no_price_is_invented(address: str, values: dict[str, Any], reason: str) -> None:
    change = edited("cost-create", address, values)[address]
    assert reason in change.unknown
    assert change.new == 0


def test_unknown_number_of_zones_is_not_free() -> None:
    raw = json.loads(json.dumps(raw_plan("cost-create")))
    for item in raw["configuration"]["root_module"]["resources"]:
        if item["address"] == "aws_vpc_endpoint.logs":
            item["expressions"]["subnet_ids"] = {"references": ["local.subnets"]}
    found = {c.address: c for c in compare(parse(raw), TABLE, lambda _: None)}
    assert "how many zones" in found["aws_vpc_endpoint.logs"].unknown


def test_elastic_ip_on_an_instance_is_counted_once() -> None:
    found = costs("PF010-good")
    assert found["aws_eip.direct"].new == Decimal("3.65")
    change = edited("PF010-good", "aws_instance.web[0]", {"associate_public_ip_address": True})
    assert change["aws_instance.web[0]"].new == Decimal("8.76")  # 730 x 0.012 and no second address


def test_three_regions_have_the_same_keys() -> None:
    keys = {region: {r.key for r in TABLE.rows if r.region == region} for region in TABLE.regions}
    assert set(keys) == {"us-east-1", "eu-central-1", "eu-west-1"}
    assert len({frozenset(names) for names in keys.values()}) == 1


def test_every_price_has_a_source_and_a_date() -> None:
    for row in TABLE.rows:
        name = f"{row.region} {row.key}"
        assert row.usd > 0, name
        assert row.source.startswith("https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/"), name
        assert f"/{row.region}/" in row.source, name
        assert row.checked >= "2026-12-27", name
        # The AWS sentence next to the price names the same amount.
        amount = row.usd / 1024 if row.key == "ebs.gp3.gibps_month" else row.usd
        assert str(amount.normalize()) in row.description, name


def test_a_repeated_key_is_an_error() -> None:
    with pytest.raises(ValueError, match="twice"):
        PriceTable([TABLE.rows[0], TABLE.rows[0]])
