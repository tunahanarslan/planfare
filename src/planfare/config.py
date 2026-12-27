"""Settings and exceptions. Both are TOML files in the repository, so every change to them is reviewed too."""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from planfare.rules import BY_ID, SEVERITIES, Finding, Settings


class ConfigError(Exception):
    """A settings file has a mistake. A gate must not guess what was meant."""


@dataclass(frozen=True)
class Config:
    max_monthly_increase: Decimal | None = None
    fail_on_unknown: bool = False
    fail_on: str = "high"
    rules: Settings = field(default_factory=Settings)
    traffic: Mapping[str, Decimal] = field(default_factory=dict)

    def usage(self, address: str) -> Decimal | None:
        """The traffic written down for a resource. An exact address wins over a pattern."""
        if address in self.traffic:
            return self.traffic[address]
        return next((amount for pattern, amount in self.traffic.items() if matches(pattern, address)), None)


@dataclass(frozen=True)
class Waiver:
    """An exception: accepted by someone, for a reason, until a date."""

    rule: str  # a rule id, or "budget"
    resource: str
    reason: str
    expires: dt.date
    max_monthly_increase: Decimal | None = None

    def covers(self, finding: Finding) -> bool:
        return self.rule == finding.rule and matches(self.resource, finding.resource)


def matches(pattern: str, address: str) -> bool:
    """Only * is special. Addresses contain [0], which the usual file patterns read as something else."""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), address) is not None


def load_config(path: Path) -> Config:
    data = _read(path)
    _known(data, {"budget", "findings", "traffic"}, str(path))
    budget, findings, traffic = (_table(data, name, path) for name in ("budget", "findings", "traffic"))
    _known(budget, {"max_monthly_increase", "fail_on_unknown"}, f"{path} [budget]")
    _known(findings, {"fail_on", "cost_tag", "subnet_percent"}, f"{path} [findings]")
    fail_on = findings.get("fail_on", "high")
    if fail_on not in (*SEVERITIES, "never"):
        raise ConfigError(f"{path}: fail_on must be low, medium, high or never, not {fail_on!r}")
    percent = findings.get("subnet_percent", 80)
    if not isinstance(percent, int) or not 1 <= percent <= 100:
        raise ConfigError(f"{path}: subnet_percent must be a whole number from 1 to 100")
    tag = findings.get("cost_tag", "CostCenter")
    if not isinstance(tag, str):
        raise ConfigError(f"{path}: cost_tag must be text")
    unknown = budget.get("fail_on_unknown", False)
    if not isinstance(unknown, bool):
        raise ConfigError(f"{path}: fail_on_unknown must be true or false")
    limit = budget.get("max_monthly_increase")
    return Config(
        max_monthly_increase=None if limit is None else _amount(limit, f"{path}: max_monthly_increase"),
        fail_on_unknown=unknown,
        fail_on=fail_on,
        rules=Settings(cost_tag=tag, subnet_percent=percent),
        traffic={name: _amount(value, f"{path}: traffic for {name}") for name, value in traffic.items()},
    )


def load_waivers(path: Path) -> tuple[Waiver, ...]:
    data = _read(path)
    _known(data, {"exception"}, str(path))
    entries = data.get("exception", [])
    if not isinstance(entries, list):
        raise ConfigError(f"{path}: write each exception as [[exception]]")
    return tuple(_waiver(entry, f"{path}: exception {number}") for number, entry in enumerate(entries, 1))


def _waiver(entry: dict[str, Any], place: str) -> Waiver:
    _known(entry, {"rule", "resource", "reason", "expires", "max_monthly_increase"}, place)
    rule, reason, expires = entry.get("rule"), entry.get("reason"), entry.get("expires")
    if rule != "budget" and rule not in BY_ID:
        raise ConfigError(f"{place}: rule must be budget or one of {', '.join(BY_ID)}, not {rule!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError(f"{place}: a reason is required")
    if not isinstance(expires, dt.date) or isinstance(expires, dt.datetime):
        raise ConfigError(f"{place}: expires must be a date without quotes, for example 2027-03-31")
    resource, limit = entry.get("resource", ""), entry.get("max_monthly_increase")
    if rule == "budget":
        if limit is None or resource:
            raise ConfigError(f"{place}: a budget exception needs max_monthly_increase and has no resource")
        return Waiver("budget", "", reason.strip(), expires, _amount(limit, place))
    if not isinstance(resource, str) or not resource or limit is not None:
        raise ConfigError(f"{place}: an exception for a rule needs a resource and has no max_monthly_increase")
    return Waiver(str(rule), resource, reason.strip(), expires)


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error


def _table(data: dict[str, Any], name: str, path: Path) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: {name} must be a table, written as [{name}]")
    return value


def _known(data: dict[str, Any], names: set[str], place: str) -> None:
    extra = sorted(set(data) - names)
    if extra:
        raise ConfigError(f"{place}: unknown setting {', '.join(extra)}. Known: {', '.join(sorted(names))}")


def _amount(value: Any, place: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ConfigError(f"{place}: write a number")
    amount = Decimal(value)
    if not amount.is_finite() or amount < 0:
        raise ConfigError(f"{place}: write a number that is not negative")
    return amount
