from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import example

from planfare.config import Config, ConfigError, Waiver, load_config, load_waivers, matches
from planfare.gate import Result, judge
from planfare.prices import load_table

TODAY = dt.date(2027, 1, 15)


def run(name: str, config: Config | None = None, *waivers: Waiver, today: dt.date = TODAY) -> Result:
    return judge(example(name), load_table(), config or Config(), waivers, today)


def waiver(rule: str, resource: str = "", expires: dt.date = TODAY, limit: int | None = None) -> Waiver:
    return Waiver(rule, resource, "agreed with the platform team", expires, None if limit is None else Decimal(limit))


def limit(amount: str) -> Config:
    return Config(max_monthly_increase=Decimal(amount), fail_on="never")


# Budget. The example adds exactly $398.104 a month.


@pytest.mark.parametrize(("amount", "passes"), [("398.11", True), ("398.104", True), ("398.10", False), ("0", False)])
def test_budget_limit(amount: str, passes: bool) -> None:
    result = run("cost-create", limit(amount))
    assert (not result.failures) is passes


def test_no_limit_means_no_budget_check() -> None:
    assert run("cost-create", Config(fail_on="never")).failures == ()


def test_a_cheaper_change_passes_a_limit_of_zero() -> None:
    result = run("cost-change", limit("0"))
    assert result.delta == Decimal("-1.65")
    assert result.failures == ()


def test_traffic_from_the_settings_counts_in_the_budget() -> None:
    config = Config(max_monthly_increase=Decimal("398.11"), fail_on="never", traffic={"aws_nat*": Decimal(1000)})
    assert run("cost-create", config).delta == Decimal("450.104")
    assert run("cost-create", config).failures


def test_resources_without_a_price_can_fail_the_check() -> None:
    result = run("cost-create", Config(fail_on="never", fail_on_unknown=True))
    assert "3 changed resources have no price in the table" in result.failures[0]


def test_budget_exception_raises_the_limit_and_does_not_remove_it() -> None:
    assert run("cost-create", limit("50"), waiver("budget", limit=400)).failures == ()
    (failure,) = run("cost-create", limit("50"), waiver("budget", limit=300)).failures
    assert "the limit is the exception of $300.00" in failure


# Findings


def test_a_new_high_finding_fails_and_a_medium_one_does_not() -> None:
    (failure,) = run("existing").failures
    assert failure.startswith("PF005 at aws_vpc_security_group_ingress_rule.ssh")


def test_fail_on_medium_and_never() -> None:
    assert [f[:5] for f in run("existing", Config(fail_on="medium")).failures] == ["PF005", "PF002"]
    assert run("existing", Config(fail_on="never")).failures == ()


def test_a_finding_that_was_there_before_never_fails() -> None:
    assert all("PF010" not in f for f in run("existing", Config(fail_on="low")).failures)


def test_exception_lets_one_finding_pass() -> None:
    result = run("existing", None, waiver("PF005", "aws_vpc_security_group_ingress_rule.ssh"))
    assert result.failures == ()
    assert [f.rule for f, _ in result.waived] == ["PF005"]


@pytest.mark.parametrize(
    "other", [waiver("PF004", "aws_vpc_security_group_ingress_rule.ssh"), waiver("PF005", "aws_security_group.app")]
)
def test_exception_for_something_else_changes_nothing(other: Waiver) -> None:
    result = run("existing", None, other)
    assert len(result.failures) == 1
    assert "matches nothing" in result.messages[0]


def test_exception_is_valid_on_its_last_day_and_not_after() -> None:
    accepted = waiver("PF005", "*ssh", expires=dt.date(2027, 1, 31))
    assert run("existing", None, accepted, today=dt.date(2027, 1, 31)).failures == ()
    late = run("existing", None, accepted, today=dt.date(2027, 2, 1))
    assert len(late.failures) == 1
    assert "ended on 2027-01-31" in late.messages[0]


def test_expired_budget_exception_does_not_count() -> None:
    old = waiver("budget", limit=400, expires=TODAY - dt.timedelta(days=1))
    assert "the limit is $50.00" in run("cost-create", limit("50"), old).failures[0]


# Files


def write(tmp_path: Path, text: str) -> Path:
    file = tmp_path / "file.toml"
    file.write_text(text, encoding="utf-8")
    return file


def test_settings_file(tmp_path: Path) -> None:
    text = """
        [budget]
        max_monthly_increase = 49.90
        fail_on_unknown = true
        [findings]
        fail_on = "medium"
        cost_tag = "Team"
        subnet_percent = 90
        [traffic]
        "aws_nat_gateway.main" = 500
        "module.vpc.*" = 20
    """
    config = load_config(write(tmp_path, text))
    assert config.max_monthly_increase == Decimal("49.90")
    assert config.fail_on_unknown
    assert (config.fail_on, config.rules.cost_tag, config.rules.subnet_percent) == ("medium", "Team", 90)
    assert config.usage("aws_nat_gateway.main") == 500
    assert config.usage("module.vpc.aws_nat_gateway.this[0]") == 20
    assert config.usage("aws_nat_gateway.other") is None


def test_empty_settings_file_means_the_defaults(tmp_path: Path) -> None:
    assert load_config(write(tmp_path, "")) == Config()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[budget]\nmax_monthly_incrase = 5", "unknown setting max_monthly_incrase"),
        ("[budgets]", "unknown setting budgets"),
        ("budget = 5", "must be a table"),
        ("[budget]\nmax_monthly_increase = -1", "not negative"),
        ("[budget]\nmax_monthly_increase = nan", "not negative"),
        ('[budget]\nmax_monthly_increase = "50"', "write a number"),
        ("[budget]\nfail_on_unknown = 1", "true or false"),
        ('[findings]\nfail_on = "critical"', "low, medium, high or never"),
        ("[findings]\nsubnet_percent = 0", "from 1 to 100"),
        ("[findings]\ncost_tag = 1", "cost_tag must be text"),
        ("[budget", "not valid TOML"),
    ],
)
def test_mistakes_in_the_settings_are_errors(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text))


def test_exceptions_file(tmp_path: Path) -> None:
    text = """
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
    """
    one, two = load_waivers(write(tmp_path, text))
    assert (one.rule, one.resource, one.expires) == ("PF005", "aws_security_group.bastion", dt.date(2027, 3, 31))
    assert (two.rule, two.max_monthly_increase) == ("budget", 120)


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ('rule = "PF005"\nresource = "a"\nexpires = 2027-01-01', "a reason is required"),
        ('rule = "PF005"\nresource = "a"\nreason = "  "\nexpires = 2027-01-01', "a reason is required"),
        ('rule = "PF005"\nresource = "a"\nreason = "x"', "expires must be a date"),
        ('rule = "PF005"\nresource = "a"\nreason = "x"\nexpires = "2027-01-01"', "expires must be a date"),
        ('rule = "PF999"\nresource = "a"\nreason = "x"\nexpires = 2027-01-01', "rule must be budget or one of"),
        ('rule = "PF005"\nreason = "x"\nexpires = 2027-01-01', "needs a resource"),
        ('rule = "budget"\nreason = "x"\nexpires = 2027-01-01', "needs max_monthly_increase"),
        ('rule = "PF005"\nresource = "a"\nreason = "x"\nexpires = 2027-01-01\nuntil = 1', "unknown setting until"),
    ],
)
def test_incomplete_exceptions_are_errors(tmp_path: Path, lines: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_waivers(write(tmp_path, f"[[exception]]\n{lines}"))


def test_patterns() -> None:
    assert matches("aws_subnet.a[0]", "aws_subnet.a[0]")
    assert not matches("aws_subnet.a[0]", "aws_subnet.a0")
    assert matches("module.*.aws_nat_gateway.*", "module.vpc.aws_nat_gateway.this[0]")
    assert not matches("aws_nat", "aws_nat_gateway.main")
