"""Decides if the change may pass."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from planfare import cost, rules
from planfare.config import Config, Waiver
from planfare.cost import CostChange
from planfare.plan import Plan
from planfare.prices import PriceTable
from planfare.rules import BY_ID, SEVERITIES, Finding, Review, money


@dataclass(frozen=True)
class Result:
    costs: tuple[CostChange, ...]
    review: Review
    config: Config
    table: PriceTable
    failures: tuple[str, ...]
    waived: tuple[tuple[Finding, Waiver], ...]
    messages: tuple[str, ...]  # about the exceptions themselves
    regions: tuple[str, ...]
    others: dict[str, int]
    sensitive: frozenset[str]

    @property
    def delta(self) -> Decimal:
        return sum((c.delta for c in self.costs), Decimal(0))

    @property
    def old_total(self) -> Decimal:
        return sum((c.old for c in self.costs), Decimal(0))

    @property
    def new_total(self) -> Decimal:
        return sum((c.new for c in self.costs), Decimal(0))

    @property
    def changed(self) -> list[CostChange]:
        return [c for c in self.costs if c.delta]

    @property
    def unknown(self) -> list[CostChange]:
        """Resources without a price that this change touches."""
        return [c for c in self.costs if c.unknown and c.kind != "none"]


def judge(plan: Plan, table: PriceTable, config: Config, waivers: tuple[Waiver, ...], today: dt.date) -> Result:
    costs = tuple(cost.compare(plan, table, config.usage))
    review = rules.review(plan, table, config.usage, config.rules)
    delta = sum((c.delta for c in costs), Decimal(0))
    valid = [w for w in waivers if w.expires >= today]
    messages = [f"The exception for {_name(w)} ended on {w.expires}: {w.reason}" for w in waivers if w not in valid]
    failures = []
    used: set[Waiver] = set()

    limit = config.max_monthly_increase
    if limit is not None and delta > limit:
        raised = max((w for w in valid if w.rule == "budget"), key=lambda w: w.max_monthly_increase or 0, default=None)
        higher = raised.max_monthly_increase if raised else None
        if raised is not None and higher is not None and delta <= higher:
            used.add(raised)
            messages.append(
                f"The increase of {money(delta)} is above the limit of {money(limit)}. An exception allows "
                f"{money(higher)} until {raised.expires}: {raised.reason}"
            )
        else:
            top = f"the exception of {money(higher)}" if higher is not None and higher > limit else money(limit)
            failures.append(f"The monthly cost rises by {money(delta)}, and the limit is {top}.")
    unknown = [c.address for c in costs if c.unknown and c.kind not in ("none", "delete")]
    if config.fail_on_unknown and unknown:
        failures.append(f"{len(unknown)} changed resources have no price in the table: {', '.join(unknown)}.")

    waived = []
    for finding in review.new:
        waiver = next((w for w in valid if w.covers(finding)), None)
        if waiver is not None:
            used.add(waiver)
            waived.append((finding, waiver))
        elif config.fail_on != "never" and _rank(finding) >= SEVERITIES.index(config.fail_on):
            failures.append(f"{finding.rule} at {finding.resource}: {BY_ID[finding.rule].title}.")
    present = (*review.new, *review.existing)
    for waiver in valid:
        if waiver.rule != "budget" and waiver not in used and not any(waiver.covers(f) for f in present):
            messages.append(f"The exception for {_name(waiver)} matches nothing and can be removed.")
    regions = {str(c.after.get("region") or plan.after.region or "") for c in plan.changes if c.after}
    return Result(
        costs=costs,
        review=review,
        config=config,
        table=table,
        failures=tuple(failures),
        waived=tuple(waived),
        messages=tuple(messages),
        regions=tuple(sorted(regions - {""})),
        others=plan.others,
        sensitive=plan.sensitive,
    )


def _rank(finding: Finding) -> int:
    return SEVERITIES.index(BY_ID[finding.rule].severity)


def _name(waiver: Waiver) -> str:
    return "the budget" if waiver.rule == "budget" else f"{waiver.rule} at {waiver.resource}"
