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


def small_plan(resources: list[tuple[str, dict[str, Any]]], region: str = "eu-central-1") -> Plan:
    """A plan written by hand for the tests with random input. Every value is known.

    Pairs of ("aws_vpc.main", {"cidr_block": ...}). A value such as "aws_vpc.main" points at that resource.
    """
    names = {address for address, _ in resources}
    changes = []
    for address, given in resources:
        values = {"id": f"id:{address}", "region": region, "tags_all": {"CostCenter": "test"}}
        for name, value in given.items():
            if isinstance(value, list):
                values[name] = [f"id:{v}" if isinstance(v, str) and v in names else v for v in value]  # type: ignore[assignment]
            else:
                values[name] = f"id:{value}" if value in names else value
        kind, name = address.split(".")
        change = {"actions": ["create"], "before": None, "after": values, "after_unknown": {}}
        changes.append({"address": address, "mode": "managed", "type": kind, "name": name, "change": change})
    return parse({"format_version": "1.2", "planned_values": {}, "resource_changes": changes})
