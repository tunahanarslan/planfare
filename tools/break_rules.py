"""Breaks the code in one place at a time and checks that a test notices.

    python tools/break_rules.py            a fixed sample, about one minute
    python tools/break_rules.py --all      every place
    python tools/break_rules.py rules.py   only one file, every place

A change that no test notices is printed. It is either a missing test or a change without an effect.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import copy
import importlib.abc
import importlib.machinery
import importlib.util
import multiprocessing
import os
import random
import sys
import time
from collections.abc import Iterator
from multiprocessing.pool import AsyncResult
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "src" / "planfare"
FILES = ("rules.py", "network.py", "cost.py", "gate.py")
TESTS = ("test_rules", "test_edges", "test_cost", "test_gate", "test_report", "test_ranges")
SECONDS = 60  # a change can also make an endless loop
SAMPLE = 100

# Changes that cannot alter a result, by a part of their line. Each one was looked at by hand.
NO_EFFECT = {
    'disk.get("iops") or 0': "0 and 1 are both below the 3,000 IOPS that are included",
    'disk.get("throughput") or 0': "0 and 1 are both below the 125 MiB/s that are included",
    "len(value) if isinstance(value, list) else 0": "the other list always has at least one item here",
    "key=lambda w: w.max_monthly_increase or 0": "every budget exception has an amount",
    "if higher is not None and higher > limit": "when both amounts are equal, the text shows the same amount",
    "first, last = 0, 65535": "no rule looks at port 0 or above 27017",
    "zip(holders, links, strict=True)": "both lists have the same length",
    "one_side is not None and hour is not None": "the table has all three prices of a region or none",
    'int(r.get("rule_no") or 0)': "every rule has a number",
    'int(rule.get("rule_number") or 0)': "every rule has a number",
    'resource.get("max_size", 0)': "the provider requires max_size",
    "needs.get(subnet.resource.address, 0)": "one address never fills a subnet, the smallest has 11",
    "max(subnet.cidr.num_addresses - AWS_KEEPS, 0)": "the smallest subnet has 16 addresses",
}

COMPARE: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
ARITHMETIC: dict[type[ast.operator], type[ast.operator]] = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.Div,
    ast.Div: ast.Mult,
}


def changed(node: ast.AST) -> ast.AST | None:
    """The same piece of code with one mistake in it."""
    new = copy.copy(node)
    if isinstance(new, ast.Compare) and type(new.ops[0]) in COMPARE:
        new.ops = [COMPARE[type(new.ops[0])](), *new.ops[1:]]
    elif isinstance(new, ast.BoolOp):
        new.op = ast.Or() if isinstance(new.op, ast.And) else ast.And()
    elif isinstance(new, ast.UnaryOp) and isinstance(new.op, ast.Not):
        return new.operand
    elif isinstance(new, ast.BinOp) and type(new.op) in ARITHMETIC:
        new.op = ARITHMETIC[type(new.op)]()
    elif isinstance(new, ast.Constant) and isinstance(new.value, bool):
        new.value = not new.value
    elif isinstance(new, ast.Constant) and isinstance(new.value, int):
        new.value += 1
    elif isinstance(new, ast.Expr) and isinstance(new.value, ast.Yield) or isinstance(new, ast.Continue):
        return ast.Pass()
    else:
        return None
    return new


def places(tree: ast.AST) -> Iterator[tuple[ast.AST, str, int | None]]:
    """Every place in functions and constants that can be changed. Annotations and assertions are left out."""
    for name, value in ast.iter_fields(tree):
        if name in ("annotation", "returns", "decorator_list", "format_spec") or isinstance(tree, ast.Assert):
            continue
        for index, node in enumerate(value) if isinstance(value, list) else ((None, value),):
            if isinstance(node, ast.AST):
                if changed(node) is not None:
                    yield tree, name, index
                yield from places(node)


def mutants(file: str) -> Iterator[tuple[str, int, str, str]]:
    tree = ast.parse((SOURCE / file).read_text(encoding="utf-8"))
    for parent, name, index in list(places(tree)):
        holder = getattr(parent, name)
        old = holder if index is None else holder[index]
        new = changed(old)
        assert new is not None
        _put(parent, name, index, new)
        text = ast.unparse(tree)
        _put(parent, name, index, old)
        label = f"{ast.unparse(old)}  ->  {ast.unparse(new)}".replace("\n", " ")
        yield file, old.lineno, label[:150], text


def _put(parent: ast.AST, name: str, index: int | None, node: ast.AST) -> None:
    if index is None:
        setattr(parent, name, node)
    else:
        getattr(parent, name)[index] = node


class Changed(importlib.abc.MetaPathFinder, importlib.abc.InspectLoader):
    """Imports one module of planfare from a changed text and everything else from the files."""

    def __init__(self, file: str, text: str) -> None:
        self.name, self.text = f"planfare.{file.removesuffix('.py')}", text

    def find_spec(self, fullname: str, path: object, target: object = None) -> importlib.machinery.ModuleSpec | None:
        return importlib.util.spec_from_loader(fullname, self) if fullname == self.name else None

    def get_source(self, fullname: str) -> str:
        return self.text


def noticed(mutant: tuple[str, int, str, str] | None) -> bool:
    """Runs the tests in this process with everything of ours imported again."""
    for name in list(sys.modules):
        if name.split(".")[0] == "planfare" or name in ("conftest", *TESTS):
            del sys.modules[name]
    finder = Changed(mutant[0], mutant[3]) if mutant else None
    if finder:
        sys.meta_path.insert(0, finder)
    try:
        with open(os.devnull, "w") as nowhere, contextlib.redirect_stdout(nowhere), contextlib.redirect_stderr(nowhere):
            files = [str(ROOT / "tests" / f"{name}.py") for name in TESTS]
            code = pytest.main(["-x", "-q", "-p", "no:cacheprovider", f"--rootdir={ROOT}", *files])
    finally:
        if finder:
            sys.meta_path.remove(finder)
    if code not in (0, 1, 2):
        raise RuntimeError(f"pytest ended with {code}")
    return code != 0


def _answer(result: AsyncResult[bool]) -> bool:
    try:
        return result.get(SECONDS)
    except multiprocessing.TimeoutError:
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", default=[], help=", ".join(FILES))
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--workers", type=int, default=5)
    options = parser.parse_args()
    started = time.monotonic()
    if noticed(None):
        print("The tests fail without any change. Fix that first.")
        return 2
    todo = [m for file in options.files or FILES for m in mutants(file)]
    total = len(todo)
    if not options.all and not options.files:
        todo = random.Random(1).sample(todo, min(SAMPLE, total))
    with multiprocessing.get_context("spawn").Pool(options.workers) as pool:
        waiting = [pool.apply_async(noticed, (mutant,)) for mutant in todo]
        results = [_answer(result) for result in waiting]
    missed = sorted((m for m, seen in zip(todo, results, strict=True) if not seen), key=lambda m: (m[0], m[1]))
    lines = {file: (SOURCE / file).read_text(encoding="utf-8").splitlines() for file in FILES}
    harmless = [m for m in missed if any(part in lines[m[0]][m[1] - 1] for part in NO_EFFECT)]
    missed = [m for m in missed if m not in harmless]
    for file, line, label, _ in missed:
        print(f"not noticed: {file}:{line}: {label}")
    seconds = time.monotonic() - started
    seen_count = len(todo) - len(missed) - len(harmless)
    print(f"{seen_count} of {len(todo)} changes noticed ({total} possible), {seconds:.0f} seconds")
    print(f"{len(harmless)} without an effect on any result, {len(missed)} missed")
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
