"""Measures how long planfare takes, as a whole process with every output written.

    uv run python tools/measure.py

The large plan is the stored plan of the VPC module, repeated with another module name each time.
"""

from __future__ import annotations

import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PLANS = Path(__file__).resolve().parent.parent / "tests" / "plans"
RUNS = 5
COPIES = 60


def repeated(plan: dict[str, Any], copies: int) -> dict[str, Any]:
    big: dict[str, Any] = json.loads(json.dumps(plan))
    calls = big["configuration"]["root_module"]["module_calls"]
    inside = [change for change in plan["resource_changes"] if change["address"].startswith("module.vpc.")]
    for number in range(2, copies + 1):
        name = f"vpc{number}"
        calls[name] = calls["vpc"]
        text = json.dumps(inside).replace("module.vpc.", f"module.{name}.")
        big["resource_changes"] += json.loads(text)
    return big


def measure(name: str, plan: dict[str, Any], folder: Path) -> None:
    file = folder / "plan.json"
    file.write_text(json.dumps(plan), encoding="utf-8")
    outputs = [f"--{kind}={folder / kind}" for kind in ("markdown", "json", "sarif")]
    seconds = []
    for _ in range(RUNS):
        begin = time.perf_counter()
        result = subprocess.run([sys.executable, "-m", "planfare", str(file), *outputs], capture_output=True)
        seconds.append(time.perf_counter() - begin)
        assert result.returncode in (0, 1), result.stderr
    findings = len(json.loads((folder / "json").read_text(encoding="utf-8"))["new"])
    size = file.stat().st_size / 1_000_000
    print(
        f"{name}: {len(plan['resource_changes'])} resources, {size:.1f} MB, {findings} findings, "
        f"median {statistics.median(seconds):.2f} s ({min(seconds):.2f} to {max(seconds):.2f}, {RUNS} runs)"
    )


def main() -> None:
    plan = json.loads((PLANS / "vpc-module.json").read_text(encoding="utf-8"))
    print(f"Python {platform.python_version()} on {platform.system()}")
    with tempfile.TemporaryDirectory() as folder:
        measure("one VPC", plan, Path(folder))
        measure(f"{COPIES} VPCs", repeated(plan, COPIES), Path(folder))


if __name__ == "__main__":
    main()
