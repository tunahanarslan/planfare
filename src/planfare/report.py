"""Writes the result for a terminal, a pull request comment, code scanning (SARIF) and other programs (JSON)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from planfare.cost import Cost, CostChange
from planfare.gate import Result
from planfare.rules import BY_ID, RULES, Finding, money, unit_price
from planfare.source import Sources

HOME = "https://github.com/tunahanarslan/planfare"
SIGNS = {"create": "+", "delete": "-", "update": "~", "replace": "±", "none": " "}
WORDS = {"create": "new", "delete": "deleted", "update": "changed", "replace": "replaced", "none": "affected"}
LEVELS = {"high": "error", "medium": "warning", "low": "note"}
ROWS = 25  # cost lines in a comment before the rest is folded
ADDRESSES = re.compile(
    r"(?<![\w.])(?:module\.[\w-]+(?:\[(?:\d+|\"(?:[^\"\\]|\\.)*\")\])?\.)*"
    r"aws_\w+\.[\w-]+(?:\[(?:\d+|\"(?:[^\"\\]|\\.)*\")\])?"
)
COMMENT_LIMIT = 60_000  # GitHub refuses a comment above 65,536 characters


def signed(amount: Decimal) -> str:
    text = money(amount)
    return text if text.startswith("-") or text == "$0.00" else f"+{text}"


def headline(result: Result) -> str:
    text = money(abs(result.delta))
    if text == "$0.00":
        return "the monthly cost does not change"
    return f"the monthly cost {'rises' if result.delta > 0 else 'falls'} by {text}"


def detail(change: CostChange) -> str:
    """What the money is for. After a change only the part that is different."""
    before, after = _labels(change.before), _labels(change.after)
    gone, added = [x for x in before if x not in after], [x for x in after if x not in before]
    text = " to ".join(", ".join(part) for part in (gone, added) if part)
    notes = change.after.notes if change.after else []
    return "; ".join([text, *notes] if text else notes)


def _labels(cost: Cost | None) -> list[str]:
    if cost is None:
        return []
    traffic = [f"{t.amount:,f} {t.unit} of traffic" for t in cost.traffic if t.amount]
    return [item.label for item in cost.items] + traffic


def _traffic(result: Result) -> list[tuple[str, str]]:
    """Prices that depend on use, for resources that this change creates or alters."""
    return [
        (c.address, ", ".join(f"{unit_price(t.price.usd)} per {t.unit}" for t in c.after.traffic if t.amount is None))
        for c in result.costs
        if c.after and c.kind != "none" and any(t.amount is None for t in c.after.traffic)
    ]


def _open(result: Result) -> list[Finding]:
    waived = {finding for finding, _ in result.waived}
    return [finding for finding in result.review.new if finding not in waived]


def _skipped(result: Result) -> str:
    counts = ", ".join(f"{count} {name}" for name, count in sorted(result.others.items()))
    return f"Resources of other providers were not looked at: {counts}." if counts else ""


def _basis(result: Result) -> str:
    traffic = "with the traffic from the settings" if result.config.traffic else "without traffic"
    return (
        f"AWS on demand prices in USD without tax, read on {result.table.checked}. "
        f"A month has 730 hours. The total is {traffic}."
    )


def terminal(result: Result) -> str:
    lines = [f"planfare: {headline(result)} ({money(result.old_total)} to {money(result.new_total)})", ""]
    if result.changed:
        width = min(max(len(c.address) for c in result.changed), 60)
        lines += [
            f"  {SIGNS[c.kind]} {c.address:<{width}}  {signed(c.delta):>12}  {detail(c)}".rstrip()
            for c in result.changed
        ]
        lines.append("")
    if traffic := _traffic(result):
        lines += ["Depends on use, not in the total:", *(f"  {address}: {text}" for address, text in traffic), ""]
    if result.unknown:
        lines += ["No price, not in the total:", *(f"  {c.address}: {c.unknown}" for c in result.unknown), ""]
    for finding in _open(result):
        rule = BY_ID[finding.rule]
        lines += [f"{rule.severity.upper()} {rule.id} {rule.title}", f"  {finding.text}", ""]
    lines += [f"Accepted until {w.expires}: {f.rule} {f.resource}: {w.reason}" for f, w in result.waived]
    lines += [f"Already there: {f.rule} {f.resource}" for f in result.review.existing]
    lines += [f"Fixed by this change: {f.rule} {f.resource}" for f in result.review.fixed]
    lines += [f"Not checked: {n.rule} {n.text}" for n in result.review.not_checked]
    lines += list(result.messages)
    lines += [_skipped(result)] if result.others else []
    lines += [_basis(result), "", "FAILED" if result.failures else "PASSED"]
    lines += [f"  {failure}" for failure in result.failures]
    return "\n".join(_clean(line, result) for line in lines) + "\n"


def markdown(result: Result) -> str:
    write = _writer(result)
    lines = [f"### planfare: {headline(result)}", ""]
    if result.failures:
        lines += ["**The check failed.**", "", *(f"- {write(failure)}" for failure in result.failures), ""]
    else:
        lines += ["The check passed.", ""]
    if result.changed:
        rows = [
            f"| {_cell(write(c.address))} | {WORDS[c.kind]} | {signed(c.delta)} | {_cell(write(detail(c)))} |"
            for c in result.changed
        ]
        head = ["| Resource | Change | USD a month | For |", "|---|---|--:|---|"]
        total = f"| **Total** | | **{signed(result.delta)}** | {money(result.old_total)} to {money(result.new_total)} |"
        lines += [*head, *rows[:ROWS], total, ""]
        if len(rows) > ROWS:
            lines += _fold(f"Smaller changes, in the total ({len(rows) - ROWS})", [*head, *rows[ROWS:]])
    if traffic := _traffic(result):
        listed = [f"- {write(address)}: {text}" for address, text in traffic]
        lines += _fold(f"Price depends on use, not in the total ({len(traffic)})", listed)
    if result.unknown:
        listed = [f"- {write(c.address)}: {write(c.unknown)}" for c in result.unknown]
        lines += _fold(f"No price in the table, not in the total ({len(result.unknown)})", listed)
    for finding in _open(result):
        rule = BY_ID[finding.rule]
        lines += [f"**{rule.id} ({rule.severity}): {rule.title}**", "", write(finding.text), ""]
    if result.waived:
        listed = [f"- {f.rule} {write(f.resource)} until {w.expires}: {write(w.reason)}" for f, w in result.waived]
        lines += ["Accepted by an exception:", "", *listed, ""]
    if result.messages:
        lines += [*(f"- {write(message)}" for message in result.messages), ""]
    if result.review.existing:
        listed = [f"- {f.rule} {write(f.text)}" for f in result.review.existing]
        lines += _fold(f"Already there before this change ({len(listed)})", listed)
    if result.review.fixed:
        lines += [
            f"Fixed by this change: {', '.join(f'{f.rule} {write(f.resource)}' for f in result.review.fixed)}.",
            "",
        ]
    if result.review.not_checked:
        listed = [f"- {n.rule} {write(n.text)}" for n in result.review.not_checked]
        lines += _fold(f"Could not be checked ({len(listed)})", listed)
    if result.others:
        lines += [write(_skipped(result)), ""]
    lines.append(f"<sub>{_basis(result)}</sub>")
    text = "\n".join(lines) + "\n"
    if len(text) > COMMENT_LIMIT:
        # Cutting inside a folded part would leave it open, so the short form holds only whole lines.
        keep = [line for line in lines[: 4 + len(result.failures)] if len(line) < 2_000][:100]
        text = "\n".join([*keep, "", "The full report is too long for a comment. It is in the output of the job.", ""])
    return text


def _fold(title: str, lines: list[str]) -> list[str]:
    return ["<details>", f"<summary>{title}</summary>", "", *lines, "", "</details>", ""]


def _writer(result: Result) -> Callable[[str], str]:
    """Addresses become code. Everything else from the plan is escaped, so it cannot format, link or mention."""

    def write(text: str) -> str:
        text = _clean(text, result)
        parts, position = [], 0
        for match in ADDRESSES.finditer(text):
            parts += [_escape(text[position : match.start()]), _code(match[0])]
            position = match.end()
        return "".join([*parts, _escape(text[position:])])

    return write


def _escape(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\`*_\[\]~#])", r"\\\1", text)
    return text.replace("@", "@\u200b").replace("://", ":\u200b//")


def _code(text: str) -> str:
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * (longest + 1)
    space = " " if longest else ""
    return f"{fence}{space}{text}{space}{fence}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _clean(text: str, result: Result) -> str:
    """One line without control characters and without anything that Terraform marks as sensitive."""
    for secret in sorted(result.sensitive, key=len, reverse=True):
        text = text.replace(secret, "(sensitive)")
    return "".join(c if c.isprintable() else " " for c in text)


def sarif(result: Result, sources: Sources, base: Path) -> dict[str, Any]:
    """New and existing findings. Code scanning itself works out which ones a pull request adds."""
    order = [rule.id for rule in RULES]
    waivers = {finding: waiver for finding, waiver in result.waived}
    results = []
    for state, findings in (("new", result.review.new), ("unchanged", result.review.existing)):
        for finding in findings:
            place = sources.find(finding.resource)
            entry: dict[str, Any] = {
                "ruleId": finding.rule,
                "ruleIndex": order.index(finding.rule),
                "level": LEVELS[BY_ID[finding.rule].severity],
                "message": {"text": _clean(finding.text, result)},
                "baselineState": state,
                "partialFingerprints": {"primaryLocationLineHash": _fingerprint(finding)},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": _uri(place.file, base) if place else "main.tf"},
                            "region": {"startLine": place.line if place else 1},
                        },
                        "logicalLocations": [{"fullyQualifiedName": _clean(finding.resource, result)}],
                    }
                ],
            }
            if finding in waivers:
                waiver = waivers[finding]
                reason = f"{waiver.reason} (until {waiver.expires})"
                entry["suppressions"] = [{"kind": "external", "justification": reason}]
            results.append(entry)
    rules = [
        {
            "id": rule.id,
            "name": rule.name,
            "shortDescription": {"text": rule.title},
            "helpUri": f"{HOME}/blob/main/docs/rules.md#{rule.id.lower()}",
            "defaultConfiguration": {"level": LEVELS[rule.severity]},
        }
        for rule in RULES
    ]
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {"tool": {"driver": {"name": "planfare", "informationUri": HOME, "rules": rules}}, "results": results}
        ],
    }


def _fingerprint(finding: Finding) -> str:
    return hashlib.sha256(f"{finding.rule} {finding.resource}".encode()).hexdigest()[:16] + ":1"


def _uri(file: Path, base: Path) -> str:
    try:
        return file.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return file.name


def as_json(result: Result) -> dict[str, Any]:
    def finding(item: Finding) -> dict[str, str]:
        rule = BY_ID[item.rule]
        return {
            "rule": item.rule,
            "severity": rule.severity,
            "resource": _clean(item.resource, result),
            "text": _clean(item.text, result),
        }

    return {
        "passed": not result.failures,
        "failures": [_clean(f, result) for f in result.failures],
        "monthly_cost": {
            "currency": "USD",
            "before": str(result.old_total),
            "after": str(result.new_total),
            "change": str(result.delta),
            "prices_read_on": result.table.checked,
        },
        "resources": [
            {
                "address": c.address,
                "change": c.kind,
                "before": str(c.old),
                "after": str(c.new),
                "unknown": c.unknown or None,
            }
            for c in result.costs
            if c.kind != "none" or c.delta
        ],
        "new": [finding(f) for f in result.review.new],
        "existing": [finding(f) for f in result.review.existing],
        "fixed": [finding(f) for f in result.review.fixed],
        "accepted": [{"rule": f.rule, "resource": f.resource, "until": str(w.expires)} for f, w in result.waived],
        "not_checked": [{"rule": n.rule, "text": _clean(n.text, result)} for n in result.review.not_checked],
        "other_providers": result.others,
    }
