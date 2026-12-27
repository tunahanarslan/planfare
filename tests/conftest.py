from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from planfare.plan import Plan, parse

PLANS = Path(__file__).parent / "plans"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--update-golden", action="store_true", help="write the expected output again")


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--update-golden"))


@cache
def raw_plan(name: str) -> Any:
    return json.loads((PLANS / f"{name}.json").read_text(encoding="utf-8"))


@cache
def example(name: str) -> Plan:
    """A plan that the real AWS provider made from the folder with this name in examples/."""
    return parse(raw_plan(name))


class Later:
    """A value that is only known after the apply. The configuration mentions the given names."""

    def __init__(self, *names: str) -> None:
        self.names = list(names)


def small_plan(resources: list[tuple[str, dict[str, Any]]], region: str = "eu-central-1") -> Plan:
    """A plan written by hand for single cases and for the tests with random input.

    Pairs of ("aws_vpc.main", {"cidr_block": ...}). A value such as "aws_vpc.main" points at that resource.
    """
    addresses = {address for address, _ in resources}

    def value_of(value: Any) -> Any:
        if isinstance(value, list):
            return [value_of(item) for item in value]
        return f"id:{value}" if isinstance(value, str) and value in addresses else value

    changes, config = [], []
    for address, given in resources:
        kind, name = address.split(".")
        later = {key: value for key, value in given.items() if isinstance(value, Later)}
        values = {"id": f"id:{address}", "region": region, "tags_all": {"CostCenter": "test"}}
        values |= {key: value_of(value) for key, value in given.items() if key not in later}
        change = {"actions": ["create"], "before": None, "after": values, "after_unknown": dict.fromkeys(later, True)}
        changes.append({"address": address, "mode": "managed", "type": kind, "name": name, "change": change})
        expressions = {key: {"references": value.names} for key, value in later.items()}
        config.append({"type": kind, "name": name, "expressions": expressions})
    return parse(
        {
            "format_version": "1.2",
            "planned_values": {},
            "configuration": {"root_module": {"resources": config}},
            "resource_changes": changes,
        }
    )
