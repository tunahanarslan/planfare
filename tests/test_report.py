from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import example, small_plan

from planfare import report
from planfare.config import Config, Waiver
from planfare.gate import Result, judge
from planfare.plan import Plan, parse
from planfare.prices import load_table
from planfare.source import Sources

ROOT = Path(__file__).parents[1]
GOLDEN = Path(__file__).parent / "golden"
TODAY = dt.date(2027, 1, 15)
SETTINGS = Config(max_monthly_increase=Decimal(100), traffic={"module.vpc.*": Decimal(500)})
ACCEPTED = Waiver("PF005", "*.ssh", "Open until the VPN is ready | asked by @ops", dt.date(2027, 1, 31))


def result(plan: Plan | str, config: Config | None = None, *waivers: Waiver) -> Result:
    return judge(example(plan) if isinstance(plan, str) else plan, load_table(), config or Config(), waivers, TODAY)


def cases() -> dict[str, str]:
    """Every output that a reader sees, for plans that together use every part of the report."""
    texts = {}
    for name, folder, found in (
        ("cost-create", "cost/create", result("cost-create", SETTINGS)),
        ("cost-change", "cost/change/after", result("cost-change")),
        ("existing", "existing/after", result("existing", None, ACCEPTED)),
        ("vpc-module", "vpc-module", result("vpc-module", SETTINGS)),
    ):
        texts[f"{name}.txt"] = report.terminal(found)
        texts[f"{name}.md"] = report.markdown(found)
        sarif = report.sarif(found, Sources(ROOT / "examples" / folder), ROOT)
        texts[f"{name}.sarif"] = json.dumps(sarif, indent=1) + "\n"
        texts[f"{name}.out.json"] = json.dumps(report.as_json(found), indent=1) + "\n"
    return texts


def test_outputs_are_the_expected_ones(update_golden: bool) -> None:
    texts = cases()
    if update_golden:
        for name, text in texts.items():
            (GOLDEN / name).write_text(text, encoding="utf-8", newline="\n")
    for name, text in texts.items():
        assert text == (GOLDEN / name).read_text(encoding="utf-8"), name


def test_total_in_the_table_is_the_sum_of_its_lines() -> None:
    text = report.markdown(result("cost-create"))
    amounts = [Decimal(m.replace("$", "").replace(",", "")) for m in re.findall(r"\| ([+-]\$[\d,.]+) \|", text)]
    total = re.search(r"\*\*([+-]\$[\d.]+)\*\*", text)
    assert total is not None
    # Each line is rounded for itself, so the sum may differ by half a cent per line.
    assert abs(sum(amounts) - Decimal(total[1].replace("$", ""))) <= Decimal("0.005") * len(amounts)


# Texts that come from the plan


def test_a_password_in_the_plan_is_never_printed() -> None:
    secret = "correct-horse-battery"
    raw = {
        "format_version": "1.2",
        "planned_values": {},
        "resource_changes": [
            {
                "address": 'aws_db_instance.shop["correct-horse-battery"]',
                "mode": "managed",
                "type": "aws_db_instance",
                "name": "shop",
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": {"engine": f"postgres {secret}", "instance_class": "db.t3.micro", "password": secret},
                    "after_unknown": {},
                    "after_sensitive": {"password": True},
                },
            }
        ],
    }
    found = result(parse(raw))
    assert found.unknown and secret in found.unknown[0].unknown  # the text would reach the report
    sarif = json.dumps(report.sarif(found, Sources(ROOT), ROOT))
    for text in (report.terminal(found), report.markdown(found), sarif):
        assert secret not in text
    assert "(sensitive)" in report.terminal(found)


def test_text_from_the_plan_cannot_format_link_or_mention() -> None:
    engine = "x</details> @octocat [click](https://example.com) **b** `c` <img src=1> | cell\n::error::made up"
    found = result(small_plan([("aws_db_instance.a", {"engine": engine, "instance_class": "db.t3.micro"})]))
    text = report.markdown(found)
    assert text.count("</details>") == text.count("<details>")
    assert "@octocat" not in text
    assert "[click]" not in text
    assert "https://" not in text
    assert "<img" not in text
    for line in (*text.splitlines(), *report.terminal(found).splitlines()):
        assert not line.strip().startswith("::")


@pytest.mark.parametrize("key", ["a`b", "a``b", "a|b", "</summary>"])
def test_strange_keys_stay_inside_code(key: str) -> None:
    address = f'aws_eip.a["{key}"]'
    plan = small_plan([("aws_eip.a", {})])
    raw_change = plan.changes[0]
    resource = raw_change.after
    assert resource is not None
    resource.address = address
    plan.after.resources = {address: resource}
    text = report.markdown(result(plan))
    code = report._code(address)
    assert code.strip("`").strip() == address
    assert max(len(run) for run in re.findall("`+", address + "`")) <= len(code) - len(code.lstrip("`"))
    assert code in text


def test_other_providers_are_named() -> None:
    raw = {"address": "x", "mode": "managed", "change": {"actions": ["create"], "before": None, "after": {}}}
    changes = [{**raw, "type": kind, "name": "x"} for kind in ("google_compute_instance", "random_id", "google_sql")]
    found = result(parse({"format_version": "1.2", "planned_values": {}, "resource_changes": changes}))
    assert "other providers were not looked at: 2 google, 1 random" in report.terminal(found)
    assert "other providers were not looked at: 2 google, 1 random" in report.markdown(found)


# Size


def test_many_lines_are_folded_and_a_huge_report_is_cut() -> None:
    def text_for(count: int) -> str:
        return report.markdown(result(small_plan([(f"aws_eip.a{i}", {}) for i in range(count)])))

    assert "Smaller changes, in the total (5)" in text_for(30)
    huge = text_for(1500)
    assert len(huge) < report.COMMENT_LIMIT
    assert huge.count("<details>") == huge.count("</details>")
    assert "the monthly cost rises by $5,475.00" in huge
    assert "It is in the output of the job" in huge


def test_a_huge_report_still_names_the_failures() -> None:
    names = [f"aws_security_group.{'long' * 20}{i}" for i in range(900)]
    rule = {"from_port": 22, "to_port": 22, "protocol": "tcp", "cidr_blocks": ["0.0.0.0/0"]}
    text = report.markdown(result(small_plan([(name, {"ingress": [rule]}) for name in names])))
    assert len(text) < report.COMMENT_LIMIT
    assert "The check failed" in text
    assert names[0] in text


# SARIF: file and line


def location(address: str, folder: str) -> tuple[str, int]:
    place = Sources(ROOT / "examples" / folder).find(address)
    assert place is not None
    return place.file.relative_to(ROOT).as_posix(), place.line


def test_line_of_a_resource() -> None:
    file, line = location("aws_vpc_security_group_ingress_rule.ssh", "existing/after")
    assert file == "examples/existing/after/main.tf"
    text = (ROOT / file).read_text(encoding="utf-8").splitlines()[line - 1]
    assert text == 'resource "aws_vpc_security_group_ingress_rule" "ssh" {'


def test_a_registry_module_leads_to_its_call() -> None:
    file, line = location("module.vpc.aws_route_table.private[0]", "vpc-module")
    assert (ROOT / file).read_text(encoding="utf-8").splitlines()[line - 1] == 'module "vpc" {'


def test_a_local_module_leads_to_the_resource(tmp_path: Path) -> None:
    (tmp_path / "net").mkdir()
    (tmp_path / "main.tf").write_text('module "a" {\n  count  = 2\n  source = "./net"\n}\n', encoding="utf-8")
    (tmp_path / "net" / "x.tf").write_text('\nresource "aws_eip" "b" {}\n', encoding="utf-8")
    place = Sources(tmp_path).find('module.a[1].aws_eip.b["k[0].x"]')
    assert place is not None
    assert (place.file.name, place.line) == ("x.tf", 2)


def test_a_resource_that_is_in_no_file_leads_to_the_first_file(tmp_path: Path) -> None:
    assert Sources(tmp_path).find("aws_eip.a") is None
    (tmp_path / "a.tf").write_text("", encoding="utf-8")
    (tmp_path / "main.tf").write_text("", encoding="utf-8")
    place = Sources(tmp_path).find("aws_eip.a")
    assert place is not None
    assert (place.file.name, place.line) == ("main.tf", 1)


def test_fingerprint_does_not_depend_on_the_line(tmp_path: Path) -> None:
    def prints(text: str) -> tuple[list[str], int]:
        (tmp_path / "main.tf").write_text(text, encoding="utf-8")
        (run,) = report.sarif(result("PF005-bad"), Sources(tmp_path), tmp_path)["runs"]
        first = run["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"]
        return [r["partialFingerprints"]["primaryLocationLineHash"] for r in run["results"]], first

    address = result("PF005-bad").review.new[0].resource
    kind, name = address.split(".")
    block = f'resource "{kind}" "{name}" {{\n}}\n'
    (one, line_one), (two, line_two) = prints(block), prints("\n\n" + block)
    assert one == two
    assert (line_one, line_two) == (1, 3)
