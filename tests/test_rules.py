from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from conftest import example, raw_plan

from planfare.plan import Plan, parse
from planfare.prices import load_table
from planfare.rules import BY_ID, RULES, Finding, Review, Settings, money, review, unit_price

GOLDEN = Path(__file__).parent / "golden" / "findings.json"
EXAMPLES = Path(__file__).parent.parent / "examples" / "rules"


def look(plan: Plan | str, **settings: Any) -> Review:
    plan = example(plan) if isinstance(plan, str) else plan
    return review(plan, load_table(), lambda _: None, Settings(**settings))


def places(findings: tuple[Finding, ...], rule: str) -> list[str]:
    return [f.resource for f in findings if f.rule == rule]


BAD = {
    "PF001": ["aws_route_table.private", "aws_route_table.second_private"],
    "PF002": ["aws_nat_gateway.a"],
    "PF003": ["aws_ec2_transit_gateway_vpc_attachment.shared", "aws_vpc_peering_connection.app_data"],
    "PF004": ["aws_subnet.db", "aws_subnet.private_app", "aws_subnet.private_jobs"],
    "PF005": [
        "aws_security_group.bastion",
        "aws_security_group.bastion",
        "aws_security_group_rule.db",
        "aws_vpc_security_group_ingress_rule.all",
    ],
    "PF006": ["aws_network_acl.inline", "aws_network_acl.separate"],
    "PF007": ["aws_subnet.app", "aws_subnet.edge[0]"],
    "PF008": ["aws_ebs_volume.untagged"],
    "PF009": ["aws_ec2_transit_gateway_vpc_attachment.data", "aws_vpc_peering_connection.app_data"],
    "PF010": ["aws_eip.old", "aws_eip.spare[0]", "aws_eip.spare[1]"],
}


@pytest.mark.parametrize("rule", BY_ID)
def test_the_wrong_example_is_found(rule: str) -> None:
    assert places(look(f"{rule}-bad").new, rule) == BAD[rule]


@pytest.mark.parametrize("rule", BY_ID)
def test_the_correct_example_is_quiet(rule: str) -> None:
    result = look(f"{rule}-good")
    assert places(result.new, rule) == []
    assert [n for n in result.not_checked if n.rule == rule] == []


def test_every_rule_has_both_examples() -> None:
    assert {(d.parent.name, d.name) for d in EXAMPLES.glob("*/*")} == {
        (rule.id, kind) for rule in RULES for kind in ("bad", "good")
    }


def test_every_text_is_one_paragraph_that_names_the_resource() -> None:
    for rule in RULES:
        for finding in look(f"{rule.id}-bad").new:
            assert "\n" not in finding.text
            assert finding.text.endswith(".")
            assert finding.resource in finding.text


def test_texts_have_not_changed(update_golden: bool) -> None:
    """All findings of all examples, word for word. Run pytest with --update-golden after a wanted change."""
    texts = {}
    for path in sorted((Path(__file__).parent / "plans").glob("*.json")):
        result = look(path.stem)
        texts[path.stem] = {
            "new": [[f.rule, f.resource, f.text] for f in result.new],
            "existing": [[f.rule, f.resource] for f in result.existing],
            "fixed": [[f.rule, f.resource] for f in result.fixed],
            "not_checked": [[n.rule, n.text] for n in result.not_checked],
        }
    if update_golden:
        GOLDEN.write_text(json.dumps(texts, indent=1) + "\n", encoding="utf-8", newline="\n")
    assert texts == json.loads(GOLDEN.read_text(encoding="utf-8"))


# What existed before the change


def test_new_existing_and_fixed_are_kept_apart() -> None:
    result = look("existing")
    assert [(f.rule, f.resource) for f in result.new] == [
        ("PF005", "aws_vpc_security_group_ingress_rule.ssh"),
        ("PF002", "aws_nat_gateway.main"),
    ]
    assert [(f.rule, f.resource) for f in result.existing] == [("PF010", "aws_eip.spare")]
    assert [(f.rule, f.resource) for f in result.fixed] == [("PF010", "aws_eip.old")]


def test_one_more_subnet_on_a_known_problem_is_new() -> None:
    """The NAT gateway already served another zone. A second subnet there makes the problem larger."""
    raw = json.loads(json.dumps(raw_plan("existing")))
    changes = {c["address"]: c["change"] for c in raw["resource_changes"]}
    changes["aws_subnet.private_a"]["before"]["availability_zone"] = "eu-central-1c"
    changes["aws_subnet.private_a"]["after"]["availability_zone"] = "eu-central-1c"
    assert places(look(parse(raw)).new, "PF002") == ["aws_nat_gateway.main"]
    # Without the new subnet the same problem is an old one.
    for address in ("aws_subnet.private_b", "aws_route_table_association.private_b"):
        changes[address].update(actions=["no-op"], after=None)
    result = look(parse(raw))
    assert places(result.new, "PF002") == []
    assert places(result.existing, "PF002") == ["aws_nat_gateway.main"]


# The most used VPC module


def test_vpc_module_findings() -> None:
    result = look("vpc-module")
    assert places(result.new, "PF001") == ["module.vpc.aws_route_table.private[0]"]
    assert places(result.new, "PF002") == ["module.vpc.aws_nat_gateway.this[0]"]
    # The module gives the address to the NAT gateway through a local value, so "unused" would be a false alarm.
    assert places(result.new, "PF010") == []
    assert "may use it" in result.not_checked[0].text


# Single conditions that the examples do not reach


def changed(name: str, edits: dict[str, dict[str, Any]]) -> Plan:
    raw = json.loads(json.dumps(raw_plan(name)))
    for item in raw["resource_changes"]:
        for key, value in edits.get(item["address"], {}).items():
            item["change"]["after"][key] = value
            item["change"]["after_unknown"].pop(key, None)
    return parse(raw)


def test_endpoint_with_hidden_route_tables_is_not_judged() -> None:
    raw = json.loads(json.dumps(raw_plan("PF001-good")))
    for item in raw["configuration"]["root_module"]["resources"]:
        if item["address"] == "aws_vpc_endpoint.s3":
            item["expressions"]["route_table_ids"] = {"references": ["local.tables"]}
    result = look(parse(raw))
    assert places(result.new, "PF001") == []
    assert [n.rule for n in result.not_checked] == ["PF001"]


def test_interface_endpoint_does_not_count_as_gateway_endpoint() -> None:
    plan = changed("PF001-good", {"aws_vpc_endpoint.s3": {"vpc_endpoint_type": "Interface"}})
    (finding,) = look(plan).new
    assert finding.rule == "PF001"
    assert "no gateway endpoint for S3." in finding.text


def test_regional_nat_gateway_has_no_zone_to_cross() -> None:
    plan = changed("PF002-bad", {"aws_nat_gateway.a": {"availability_mode": "regional"}})
    assert places(look(plan).new, "PF002") == []


def test_peering_with_a_vpc_outside_the_plan_is_not_judged() -> None:
    plan = changed("PF003-bad", {"aws_vpc_peering_connection.app_data": {"peer_vpc_id": "vpc-0123456789abcdef0"}})
    result = look(plan)
    assert places(result.new, "PF003") == ["aws_ec2_transit_gateway_vpc_attachment.shared"]
    assert {n.rule for n in result.not_checked} == {"PF003", "PF009"}


@pytest.mark.parametrize(
    ("ports", "protocol", "found"),
    [
        ((22, 22), "tcp", True),
        ((21, 21), "tcp", False),
        ((23, 1000), "tcp", False),
        ((0, 65535), "tcp", True),
        ((22, 22), "6", True),
        ((22, 22), "udp", False),
        ((6379, 6379), "tcp", True),
    ],
)
def test_ports(ports: tuple[int, int], protocol: str, found: bool) -> None:
    rule = {"from_port": ports[0], "to_port": ports[1], "ip_protocol": protocol}
    plan = changed("PF005-bad", {"aws_vpc_security_group_ingress_rule.all": rule})
    assert ("aws_vpc_security_group_ingress_rule.all" in places(look(plan).new, "PF005")) is found


def test_limit_of_the_subnet_rule_can_be_changed() -> None:
    assert places(look("PF007-bad", subnet_percent=82).new, "PF007") == ["aws_subnet.edge[0]"]


def test_other_tag_name_and_no_tag() -> None:
    assert places(look("PF008-good", cost_tag="Team").new, "PF008") == ["aws_ebs_volume.data"]
    assert places(look("PF008-bad", cost_tag="").new, "PF008") == []


def test_tag_with_an_unknown_value_is_not_judged() -> None:
    raw = json.loads(json.dumps(raw_plan("PF008-good")))
    change = raw["resource_changes"][0]["change"]
    change["after"]["tags_all"] = {}
    change["after_unknown"]["tags_all"] = True
    result = look(parse(raw))
    assert places(result.new, "PF008") == []
    assert [n.rule for n in result.not_checked] == ["PF008"]


def test_region_without_prices_says_so() -> None:
    raw = json.loads(json.dumps(raw_plan("PF001-bad")).replace("eu-central-1", "ap-south-1"))
    (first, *_) = look(parse(raw)).new
    assert "The price for this region is not in the table." in first.text
    assert "$" not in first.text


def test_money() -> None:
    assert money(Decimal("1234.565")) == "$1,234.57"
    assert money(Decimal("-0.5")) == "-$0.50"
    assert unit_price(Decimal("0.052")) == "$0.052"
    assert unit_price(Decimal("0.01")) == "$0.01"
    assert unit_price(Decimal("0.1")) == "$0.10"
