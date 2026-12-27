from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from planfare.plan import Plan, parse

PLANS = Path(__file__).parent / "plans"


@cache
def raw_plan(name: str) -> Any:
    return json.loads((PLANS / f"{name}.json").read_text(encoding="utf-8"))


@cache
def example(name: str) -> Plan:
    """A plan that the real AWS provider made from the folder with this name in examples/."""
    return parse(raw_plan(name))
