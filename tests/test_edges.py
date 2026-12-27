"""Single cases that the Terraform examples do not cover. tools/break_rules.py showed that they were missing."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from conftest import Later, small_plan

from planfare.config import Config, Waiver
from planfare.cost import Cost, compare
from planfare.gate import judge
from planfare.network import Network, covers_everyone, ipv4
from planfare.plan import Plan
from planfare.prices import load_table
from planfare.rules import Review, Settings, _join, review

Parts = list[tuple[str, dict[str, Any]]]
VPC: Parts = [("aws_vpc.main", {"cidr_block": "10.0.0.0/16"})]


def cost(address: str, *resources: tuple[str, dict[str, Any]], region: str = "eu-central-1") -> Cost:
    (found,) = [
        c for c in compare(small_plan(list(resources), region), load_table(), lambda _: None) if c.address == address
    ]
    assert found.after is not None
    return found.after


def look(resources: Parts, **settings: Any) -> Review:
    return review(small_plan(resources), load_table(), lambda _: None, Settings(**settings))


def found(result: Review, rule: str) -> list[str]:
    return [f.resource for f in result.new if f.rule == rule]


def silent(result: Review, rule: str) -> list[str]:
    """What the rule could not check."""
    return [n.text.split(":")[0] for n in result.not_checked if n.rule == rule]


# Cost


def test_region_from_the_zone() -> None:
    volume = {"size": 10, "type": "gp3", "region": None, "availability_zone": "eu-west-1b"}
    assert cost("aws_ebs_volume.a", ("aws_ebs_volume.a", volume)).monthly == Decimal("0.88")


def test_own_elastic_ip_of_a_load_balancer_is_not_counted_twice() -> None:
    mapping = [{"subnet_id": "a", "allocation_id": "eipalloc-1"}, {"subnet_id": "b"}, {"subnet_id": "c"}]
    labels = [i.label for i in cost("aws_lb.a", ("aws_lb.a", {"subnet_mapping": mapping, "internal": False})).items]
    assert labels == ["application load balancer hours", "2 public IPv4 addresses"]
    mapping = [{"subnet_id": "a", "allocation_id": "eipalloc-1"}]
    assert len(cost("aws_lb.a", ("aws_lb.a", {"subnet_mapping": mapping, "internal": False})).items) == 1


def test_load_balancer_that_may_be_internal() -> None:
    values = {"internal": Later("var.internal"), "subnets": ["subnet-1", "subnet-2"]}
    result = cost("aws_lb.a", ("aws_lb.a", values))
    assert len(result.items) == 1
    assert result.notes == ["the plan does not say if the load balancer is public"]


def test_disks_of_an_instance() -> None:
    values = {
        "instance_type": "t3.micro",
        "root_block_device": [{"volume_size": 20}],
        "ebs_block_device": [{"volume_size": 100, "volume_type": "gp3"}, {"volume_size": 50}],
    }
    result = cost("aws_instance.a", ("aws_instance.a", values))
    assert [i.label for i in result.items] == ["t3.micro Linux hours", "100 GB gp3 disk", "50 GB gp2 disk"]
    assert result.notes == ["the size of the root disk is not in the plan"]


def test_database() -> None:
    values = {"engine": "mysql", "instance_class": "db.t3.micro", "allocated_storage": 20, "publicly_accessible": True}
    result = cost("aws_db_instance.a", ("aws_db_instance.a", values))
    assert [i.label for i in result.items] == [
        "db.t3.micro mysql hours in one zone",
        "20 GB gp2 storage",
        "1 public IPv4 address",
    ]
    assert result.notes == []
    fast = cost("aws_db_instance.a", ("aws_db_instance.a", {**values, "storage_type": "gp3", "iops": 12000}))
    assert fast.notes == ["extra IOPS are not counted"]
    assert "not in the plan" in cost("aws_db_instance.a", ("aws_db_instance.a", {"engine": "mysql"})).unknown


# Route tables

GATEWAY: Parts = [*VPC, ("aws_internet_gateway.main", {"vpc_id": "aws_vpc.main"})]
PRIVATE = (
    "aws_subnet.private",
    {"vpc_id": "aws_vpc.main", "cidr_block": "10.0.1.0/24", "availability_zone": "eu-central-1a"},
)
TABLE = ("aws_route_table.a", {"vpc_id": "aws_vpc.main"})
ASSOCIATION = (
    "aws_route_table_association.a",
    {"subnet_id": "aws_subnet.private", "route_table_id": "aws_route_table.a"},
)
TO_INTERNET = {"destination_cidr_block": "0.0.0.0/0", "gateway_id": "aws_internet_gateway.main"}


@pytest.mark.parametrize(
    ("target", "public"),
    [("igw-0123", True), ("aws_internet_gateway.main", True), ("vgw-0123", False), ("local", False)],
)
@pytest.mark.parametrize("inline", [True, False])
def test_what_makes_a_subnet_public(target: str, public: bool, inline: bool) -> None:
    if inline:
        gateway = f"id:{target}" if target.startswith("aws_") else target
        table = ("aws_route_table.a", {**TABLE[1], "route": [{"cidr_block": "0.0.0.0/0", "gateway_id": gateway}]})
        resources = [*GATEWAY, PRIVATE, table, ASSOCIATION]
    else:
        route = {**TO_INTERNET, "route_table_id": "aws_route_table.a", "gateway_id": target}
        resources = [*GATEWAY, PRIVATE, TABLE, ASSOCIATION, ("aws_route.a", route)]
    assert (found(look(resources), "PF004") == ["aws_subnet.private"]) is public


@pytest.mark.parametrize("reference", ["aws_vpc.main", Later("aws_vpc.main.main_route_table_id", "aws_vpc.main")])
def test_route_in_the_main_route_table_of_a_vpc(reference: Any) -> None:
    route = ("aws_route.a", {**TO_INTERNET, "route_table_id": reference})
    result = look([*GATEWAY, PRIVATE, route])
    assert found(result, "PF004") == ["aws_subnet.private"]
    assert "but the main route table of aws_vpc.main sends 0.0.0.0/0" in result.new[0].text


def test_route_with_the_known_id_of_a_main_route_table() -> None:
    vpcs: Parts = [
        ("aws_vpc.other", {"cidr_block": "10.1.0.0/16", "main_route_table_id": "rtb-2"}),
        ("aws_vpc.main", {"cidr_block": "10.0.0.0/16", "main_route_table_id": "rtb-1"}),
    ]
    gateway = ("aws_internet_gateway.main", {"vpc_id": "aws_vpc.main"})
    route = ("aws_route.a", {**TO_INTERNET, "route_table_id": "rtb-1"})
    assert found(look([*vpcs, gateway, PRIVATE, route]), "PF004") == ["aws_subnet.private"]


def test_adopted_default_route_table() -> None:
    vpcs: Parts = [
        ("aws_vpc.other", {"cidr_block": "10.1.0.0/16", "default_route_table_id": "rtb-2"}),
        ("aws_vpc.main", {"cidr_block": "10.0.0.0/16", "default_route_table_id": "rtb-1"}),
    ]
    gateway = ("aws_internet_gateway.main", {"vpc_id": "aws_vpc.main"})
    table = ("aws_default_route_table.a", {"default_route_table_id": "rtb-1"})
    for owner in ("aws_default_route_table.a", "aws_vpc.main"):
        result = look([*vpcs, gateway, PRIVATE, table, ("aws_route.a", {**TO_INTERNET, "route_table_id": owner})])
        assert found(result, "PF004") == ["aws_subnet.private"]
        assert "but aws_default_route_table.a sends" in result.new[0].text


def test_main_route_table_association() -> None:
    route = ("aws_route.a", {**TO_INTERNET, "route_table_id": "aws_route_table.a"})
    chosen = {"vpc_id": "aws_vpc.main", "route_table_id": "aws_route_table.a"}
    base = [*GATEWAY, PRIVATE, TABLE, route]
    assert found(look(base), "PF004") == []
    assert found(look([*base, ("aws_main_route_table_association.a", chosen)]), "PF004") == ["aws_subnet.private"]
    for part in ({"vpc_id": "vpc-0"}, {"route_table_id": "rtb-0"}):
        result = look([*base, ("aws_main_route_table_association.a", {**chosen, **part})])
        assert found(result, "PF004") == []


def test_subnet_with_an_uncertain_association_is_not_judged() -> None:
    route = ("aws_route.a", {**TO_INTERNET, "route_table_id": "aws_vpc.main"})
    hidden = (
        "aws_route_table_association.a",
        {"subnet_id": Later("local.subnet"), "route_table_id": "aws_route_table.a"},
    )
    result = look([*GATEWAY, PRIVATE, TABLE, route, hidden])
    assert found(result, "PF004") == []
    assert silent(result, "PF004") == ["aws_subnet.private"]
    outside = ("aws_subnet.private", {**PRIVATE[1], "vpc_id": "vpc-0"})
    assert silent(look([*GATEWAY, outside]), "PF004") == ["aws_subnet.private"]
    assert silent(look([*GATEWAY, PRIVATE]), "PF004") == []


# NAT gateways


def nat(**changes: Any) -> Parts:
    public = ("aws_subnet.front", {**PRIVATE[1], "cidr_block": "10.0.2.0/24"})
    route = {
        "destination_cidr_block": "0.0.0.0/0",
        "nat_gateway_id": "aws_nat_gateway.a",
        "route_table_id": "aws_route_table.a",
    }
    parts = {
        "vpc": GATEWAY[0],
        "front": public,
        "nat": ("aws_nat_gateway.a", {"subnet_id": "aws_subnet.front"}),
        "subnet": PRIVATE,
        "table": TABLE,
        "association": ASSOCIATION,
        "route": ("aws_route.a", route),
    }
    for name, values in changes.items():
        parts[name] = (parts[name][0], {**parts[name][1], **values})
    return list(parts.values())


def test_nat_rules_say_when_they_cannot_decide() -> None:
    assert silent(look(nat()), "PF002") == []
    assert found(look(nat()), "PF001") == ["aws_route_table.a"]
    assert silent(look(nat(table={"vpc_id": "vpc-0"})), "PF001") == ["aws_route_table.a"]
    assert silent(look(nat(route={"nat_gateway_id": "nat-0"})), "PF002") == ["aws_subnet.private"]
    assert silent(look(nat(subnet={"availability_zone": None})), "PF002") == ["aws_subnet.private"]
    assert silent(look(nat(nat={"subnet_id": "subnet-0"})), "PF002") == ["aws_nat_gateway.a"]


# Peering and transit gateway


def peering(**route: Any) -> Parts:
    values = {"route_table_id": "aws_route_table.a", "destination_cidr_block": "10.1.0.0/16", **route}
    back = {"route_table_id": "aws_route_table.b", "vpc_peering_connection_id": "aws_vpc_peering_connection.a"}
    return [
        *VPC,
        ("aws_vpc.other", {"cidr_block": "10.1.0.0/16"}),
        ("aws_vpc_peering_connection.a", {"vpc_id": "aws_vpc.main", "peer_vpc_id": "aws_vpc.other"}),
        ("aws_vpc_peering_connection.b", {"vpc_id": "aws_vpc.main", "peer_vpc_id": "aws_vpc.other"}),
        TABLE,
        ("aws_route_table.b", {"vpc_id": "aws_vpc.other"}),
        ("aws_route.back", {"destination_cidr_block": "10.0.0.0/16", **back}),
        ("aws_route.there", values),
    ]


def test_route_of_a_peering() -> None:
    first, second = "aws_vpc_peering_connection.a", "aws_vpc_peering_connection.b"
    assert found(look(peering(vpc_peering_connection_id=first)), "PF009") == [second]
    # A route to the other peering or to something else does not help the first one.
    assert found(look(peering(vpc_peering_connection_id=second)), "PF009") == [first, second]
    assert found(look(peering(nat_gateway_id="nat-0")), "PF009") == [first, second]


def test_route_of_a_peering_that_the_plan_does_not_settle() -> None:
    unknown_target = look(peering(vpc_peering_connection_id="pcx-0"))
    assert found(unknown_target, "PF009") == []
    assert silent(unknown_target, "PF009") == ["aws_vpc_peering_connection.a", "aws_vpc_peering_connection.b"]
    unknown_table = look(peering(route_table_id="rtb-0", vpc_peering_connection_id="aws_vpc_peering_connection.a"))
    assert silent(unknown_table, "PF009") == ["aws_vpc_peering_connection.a"]


def attachment(route: dict[str, Any], **values: Any) -> Parts:
    link = {"vpc_id": "aws_vpc.main", "transit_gateway_id": "aws_ec2_transit_gateway.hub", **values}
    way = {"route_table_id": "aws_route_table.a", "destination_cidr_block": "10.0.0.0/8", **route}
    return [
        *VPC,
        TABLE,
        ("aws_ec2_transit_gateway.hub", {}),
        ("aws_ec2_transit_gateway_vpc_attachment.a", link),
        ("aws_route.a", way),
    ]


def test_route_of_a_transit_gateway() -> None:
    name = "aws_ec2_transit_gateway_vpc_attachment.a"
    good = {"transit_gateway_id": "aws_ec2_transit_gateway.hub"}
    assert found(look(attachment(good)), "PF009") == []
    assert silent(look(attachment(good)), "PF009") == []
    assert found(look(attachment({"nat_gateway_id": "nat-0"})), "PF009") == [name]
    assert silent(look(attachment({"transit_gateway_id": "tgw-0"})), "PF009") == [name]
    for outside in ({"vpc_id": "vpc-0"}, {"transit_gateway_id": "tgw-0"}):
        assert silent(look(attachment(good, **outside)), "PF009") == [name]
    assert silent(look(attachment(good, vpc_id="vpc-0")), "PF003") == [name]
    assert silent(look(attachment(good, transit_gateway_id=Later("local.hub"))), "PF003") == [name]


def test_attachments_to_the_same_gateway_outside_the_plan() -> None:
    other = {"vpc_id": "aws_vpc.other", "transit_gateway_id": "tgw-0"}
    resources = [
        *attachment({}, transit_gateway_id="tgw-0"),
        ("aws_vpc.other", {"cidr_block": "10.0.128.0/17"}),
        ("aws_ec2_transit_gateway_vpc_attachment.b", other),
    ]
    assert found(look(resources), "PF003") == ["aws_ec2_transit_gateway_vpc_attachment.b"]


# Security groups and network ACLs


@pytest.mark.parametrize("port", [22, 1433, 1521, 3306, 3389, 5432, 6379, 27017])
def test_each_port_alone(port: int) -> None:
    def rule(first: int, last: int) -> Parts:
        values = {"ip_protocol": "tcp", "from_port": first, "to_port": last, "cidr_ipv4": "0.0.0.0/0"}
        return [("aws_vpc_security_group_ingress_rule.a", values)]

    assert found(look(rule(port, port)), "PF005")
    assert not found(look(rule(port + 1, port + 1)), "PF005")
    assert not found(look(rule(port - 1, port - 1)), "PF005")


def test_every_protocol_means_every_port() -> None:
    rule = {"protocol": "-1", "from_port": 0, "to_port": 0, "cidr_blocks": ["0.0.0.0/0"]}
    assert found(look([("aws_security_group.a", {"ingress": [rule]})]), "PF005") == ["aws_security_group.a"]


def test_ranges_that_are_not_written_well() -> None:
    assert covers_everyone(("not a range", "0.0.0.0/0"))
    assert covers_everyone(("10.1.2.3/0",))
    assert not covers_everyone(("not a range",))
    assert str(ipv4("10.0.0.9/24")) == "10.0.0.0/24"
    assert ipv4("10.0.0.0/99") is None


def acl(**values: Any) -> dict[str, Any]:
    allow = {"network_acl_id": "aws_network_acl.a", "rule_number": 100, "rule_action": "allow", "protocol": "-1"}
    return {**allow, "cidr_block": "0.0.0.0/0", "egress": False, **values}


@pytest.mark.parametrize(
    ("values", "open_list"),
    [
        ({}, True),
        ({"protocol": "all"}, True),
        ({"egress": True}, False),
        ({"protocol": "6"}, False),
        ({"cidr_block": "10.0.0.0/8"}, False),
        ({"rule_action": "deny"}, False),
        ({"network_acl_id": "acl-0"}, False),
    ],
)
def test_network_acl(values: dict[str, Any], open_list: bool) -> None:
    result = look([("aws_network_acl.a", {}), ("aws_network_acl_rule.a", acl(**values))])
    assert bool(found(result, "PF006")) is open_list


# Subnet sizes


def used(cidr: str | None, *others: tuple[str, dict[str, Any]], percent: int = 100) -> list[str]:
    subnet = ("aws_subnet.a", {"vpc_id": "aws_vpc.main", "cidr_block": cidr})
    result = look([*VPC, subnet, *others], subnet_percent=percent)
    return [f.text for f in result.new if f.rule == "PF007"]


def test_what_takes_addresses() -> None:
    cards = [(f"aws_network_interface.a{i}", {"subnet_id": "aws_subnet.a"}) for i in range(10)]
    assert used("10.0.0.0/28", *cards) == []
    (text,) = used("10.0.0.0/28", *cards, ("aws_network_interface.x", {"subnet_id": "aws_subnet.a"}))
    assert "need 11, which is 100% of them" in text
    many = {"subnet_id": "aws_subnet.a", "private_ips": [f"10.0.0.{i}" for i in range(4, 16)]}
    (text,) = used("10.0.0.0/28", ("aws_network_interface.x", many))
    assert "need 12, which is more than it has" in text


def test_autoscaling_group_is_spread_over_its_subnets() -> None:
    group = {"vpc_zone_identifier": ["aws_subnet.a", "aws_subnet.b"], "max_size": 21}
    other = ("aws_subnet.b", {"vpc_id": "aws_vpc.main", "cidr_block": "10.0.1.0/24"})
    (text,) = used("10.0.0.0/28", ("aws_autoscaling_group.a", group), other)
    assert "need 11," in text
    assert used("10.0.0.0/28", ("aws_autoscaling_group.a", {**group, "max_size": 20}), other) == []


def test_suggested_range_is_never_larger_than_aws_allows() -> None:
    (text,) = used("10.0.0.0/18", ("aws_instance.a", {"subnet_id": "aws_subnet.a"}), percent=0)
    assert "for example a /16 with 65,531 usable addresses" in text
    assert used(None, ("aws_instance.a", {"subnet_id": "aws_subnet.a"})) == []


# Public addresses


def test_address_that_a_load_balancer_uses() -> None:
    address = ("aws_eip.a", {"allocation_id": "eipalloc-1"})
    balancer = {"load_balancer_type": "network", "subnet_mapping": [{"subnet_id": "s", "allocation_id": "eipalloc-1"}]}
    assert found(look([address]), "PF010") == ["aws_eip.a"]
    assert found(look([address, ("aws_lb.a", balancer)]), "PF010") == []


# Exceptions and lists


def gate(delta_limit: str, *waivers: Waiver) -> tuple[tuple[str, ...], tuple[str, ...]]:
    plan: Plan = small_plan([("aws_eip.a", {})])  # $3.65 a month
    config = Config(max_monthly_increase=Decimal(delta_limit), fail_on="never")
    result = judge(plan, load_table(), config, waivers, dt.date(2027, 1, 1))
    return result.failures, result.messages


def budget(amount: str, expires: dt.date = dt.date(2027, 1, 1)) -> Waiver:
    return Waiver("budget", "", "agreed", expires, Decimal(amount))


def test_the_highest_budget_exception_counts_and_its_exact_amount_passes() -> None:
    assert gate("1", budget("2"), budget("3.65"), budget("3"))[0] == ()
    assert "exception of $3.64" in gate("1", budget("3.64"))[0][0]
    assert "the limit is $2.00" in gate("2", budget("1"))[0][0]
    assert "The exception for the budget ended on 2026-12-31" in gate("2", budget("9", dt.date(2026, 12, 31)))[1][0]


def test_long_lists_are_shortened() -> None:
    assert _join(list("abcde")) == "a, b, c, d and e"
    assert _join(list("abcdefg")) == "a, b, c, d, e and 2 more"


def test_route_block_with_fewer_marks_than_routes() -> None:
    plan = small_plan([*GATEWAY, TABLE])
    table = plan.after.resources["aws_route_table.a"]
    table.values["route"] = [{"cidr_block": "0.0.0.0/0", "gateway_id": "igw-1"}] * 2
    table.unknown = {"route": [{}]}
    assert [r.kind for r in Network(plan.after).tables["aws_route_table.a"].routes] == ["internet", "internet"]
