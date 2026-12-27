from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from conftest import PLANS, example, raw_plan

from planfare.plan import PlanError, _longest_only, load, parse

EXAMPLES = Path(__file__).parent.parent / "examples"


def targets(plan: str, address: str, attribute: str, *types: str) -> list[str]:
    graph = example(plan).after
    return [r.address for r in graph.links(graph.resources[address], attribute, *types).targets]


@pytest.mark.parametrize("path", sorted(PLANS.glob("*.json")), ids=lambda p: p.stem)
def test_stored_plan_belongs_to_the_current_example(path: Path) -> None:
    info = json.loads(path.read_text(encoding="utf-8"))["planfare_example"]
    folder = EXAMPLES / info["name"]
    if not folder.is_dir():
        folder = EXAMPLES / "rules" / info["name"]
    files = [EXAMPLES / "provider.tf", *sorted(folder.rglob("*.tf"))]
    text = "".join(f"{f.relative_to(EXAMPLES).as_posix()}\n{f.read_text(encoding='utf-8')}" for f in files)
    assert hashlib.sha256(text.encode()).hexdigest()[:16] == info["digest"], "run tools/make_plans.py"


def test_direct_reference() -> None:
    assert targets("PF001-bad", "aws_subnet.private", "vpc_id", "aws_vpc") == ["aws_vpc.main"]


def test_count_uses_the_same_position() -> None:
    name = "aws_route_table_association.private[1]"
    assert targets("PF002-bad", name, "subnet_id", "aws_subnet") == ["aws_subnet.private[1]"]
    assert targets("PF002-bad", name, "route_table_id", "aws_route_table") == ["aws_route_table.private"]


def test_for_each_uses_the_same_key() -> None:
    name = 'aws_nat_gateway.zone["eu-central-1b"]'
    assert targets("PF002-good", name, "subnet_id", "aws_subnet") == ['aws_subnet.public["eu-central-1b"]']


def test_literal_index_and_splat() -> None:
    assert targets("PF007-bad", "aws_instance.edge[3]", "subnet_id", "aws_subnet") == ["aws_subnet.edge[0]"]
    assert targets("PF007-bad", "aws_lb.edge", "subnets", "aws_subnet") == [
        "aws_subnet.edge[0]",
        "aws_subnet.edge[1]",
    ]


def test_known_ids_after_the_first_apply() -> None:
    plan = "existing"
    assert targets(plan, "aws_nat_gateway.main", "subnet_id", "aws_subnet") == ["aws_subnet.public"]
    assert targets(plan, "aws_nat_gateway.main", "allocation_id", "aws_eip") == ["aws_eip.nat"]
    # The new association mixes an unknown subnet with a known route table.
    new = "aws_route_table_association.private_b"
    assert targets(plan, new, "subnet_id", "aws_subnet") == ["aws_subnet.private_b"]
    assert targets(plan, new, "route_table_id", "aws_route_table") == ["aws_route_table.private"]


def test_output_of_a_module_with_an_index() -> None:
    assert targets("vpc-module", "aws_instance.app", "subnet_id", "aws_subnet") == [
        "module.vpc.aws_subnet.private[0]"
    ]


def test_element_of_a_shorter_list() -> None:
    name = "module.vpc.aws_route_table_association.private[2]"
    assert targets("vpc-module", name, "route_table_id", "aws_route_table") == [
        "module.vpc.aws_route_table.private[0]"
    ]


def test_local_value_is_reported_as_not_known() -> None:
    graph = example("vpc-module").after
    links = graph.links(graph.resources["module.vpc.aws_nat_gateway.this[0]"], "allocation_id", "aws_eip")
    assert links.targets == ()
    assert links.incomplete


def test_id_outside_the_plan_is_reported_as_not_known() -> None:
    raw = json.loads(json.dumps(raw_plan("existing")))
    for item in raw["resource_changes"]:
        if item["address"] == "aws_security_group.app":
            item["change"]["after"]["vpc_id"] = "vpc-0123456789abcdef0"
    graph = parse(raw).after
    links = graph.links(graph.resources["aws_security_group.app"], "vpc_id", "aws_vpc")
    assert links.targets == ()
    assert links.incomplete


def test_change_kinds() -> None:
    kinds = {c.address: c.kind for c in example("cost-change").changes}
    assert kinds["aws_lb.web"] == "replace"
    assert kinds["aws_nat_gateway.main[1]"] == "delete"
    assert kinds["aws_instance.app"] == "update"
    assert kinds["aws_vpc.main"] == "none"


def test_only_the_longest_mention_counts() -> None:
    names = ["aws_subnet.a[0].id", "aws_subnet.a[0]", "aws_subnet.a", "aws_subnet.ab"]
    assert _longest_only(names) == ["aws_subnet.a[0].id", "aws_subnet.ab"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not json", "is not JSON"),
        ("[]", "not a Terraform plan"),
        ('{"format_version": "1.0"}', "not a Terraform plan"),
        ('{"format_version": "2.0", "planned_values": {}}', "format 2.0"),
        ('{"format_version": "1.2", "planned_values": {}, "errored": true}', "stopped with an error"),
    ],
)
def test_wrong_input_gets_a_clear_message(tmp_path: Path, text: str, message: str) -> None:
    file = tmp_path / "plan.json"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(PlanError, match=message):
        load(file)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="cannot read"):
        load(tmp_path / "nothing.json")
