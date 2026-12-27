"""Makes tests/plans/*.json from examples/ with the real AWS provider and no AWS account.

    uv run --group plans python tools/make_plans.py              # every example whose files changed
    uv run --group plans python tools/make_plans.py --all        # every example
    uv run --group plans python tools/make_plans.py PF001/bad    # one example
    uv run --group plans python tools/make_plans.py --all --check  # compare with the stored plans

One provider process serves every plan, so its start cost is paid once. Its API address points at moto, an AWS
simulator on this computer. Nothing can reach AWS. An example with a before/ folder is applied to moto first,
so the plan is a change to resources that already have ids.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from planfare.config import Config
from planfare.gate import judge
from planfare.plan import parse
from planfare.prices import load_table
from planfare.report import as_json

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
PLANS = ROOT / "tests" / "plans"
WORK = ROOT / "work" / "plans"
WORKERS = 3
PROVIDER = "registry.terraform.io/hashicorp/aws"


def cases() -> dict[str, Path]:
    found = {f"{d.parent.name}/{d.name}": d for d in sorted(EXAMPLES.glob("rules/*/*")) if d.is_dir()}
    found |= {"cost/create": EXAMPLES / "cost" / "create", "cost/change": EXAMPLES / "cost" / "change"}
    found |= {"existing": EXAMPLES / "existing", "vpc-module": EXAMPLES / "vpc-module"}
    return found


def plan_file(name: str) -> Path:
    return PLANS / f"{name.replace('/', '-')}.json"


def digest(source: Path) -> str:
    """The files a plan depends on. Stored next to the plan to see when it is out of date."""
    files = [EXAMPLES / "provider.tf", *sorted(source.rglob("*.tf"))]
    text = "".join(f"{f.relative_to(EXAMPLES).as_posix()}\n{f.read_text(encoding='utf-8')}" for f in files)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def terraform(folder: Path, env: dict[str, str], *args: str) -> str:
    command = ["terraform", f"-chdir={folder}", *args]
    result = subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(command)}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def start_moto(env: dict[str, str]) -> tuple[subprocess.Popen[bytes], str]:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "moto.server", "-H", "127.0.0.1", "-p", str(port)]
    log = (WORK / "moto.log").open("wb")
    process = subprocess.Popen(command, env=env, stdout=log, stderr=log)
    for _ in range(120):
        try:
            urllib.request.urlopen(f"{url}/moto-api/", timeout=1).close()
            return process, url
        except OSError:
            time.sleep(0.25)
    process.kill()
    raise SystemExit("moto did not start, see work/plans/moto.log")


def start_provider(env: dict[str, str]) -> tuple[subprocess.Popen[bytes], str]:
    base = WORK / "provider"
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLES / "provider.tf", base)
    version = re.search(r'version = "([\d.]+)"', (base / "provider.tf").read_text(encoding="utf-8"))
    assert version
    installed = base / ".terraform" / "providers" / PROVIDER / version[1]
    if not installed.is_dir():  # about 800 MB, so it is kept in work/
        terraform(base, env, "init", "-input=false", "-no-color")
    binary = next(installed.glob("*/terraform-provider-aws*"))
    log = WORK / "provider.log"
    # In debug mode the provider writes 90 MB of trace lines unless every logger is switched off.
    loggers = (
        "SDK",
        "SDK_FRAMEWORK",
        "SDK_MUX",
        "SDK_PROTO",
        "SDK_HELPER_SCHEMA",
        "PROVIDER",
        "PROVIDER_AWS",
    )
    quiet = env | {"TF_LOG": "OFF"} | {f"TF_LOG_{name}": "OFF" for name in loggers}
    process = subprocess.Popen([str(binary), "-debug"], env=quiet, stdout=log.open("wb"), stderr=log.open("ab"))
    for _ in range(480):  # the first start reads 800 MB from the disk
        match = re.search(r"TF_REATTACH_PROVIDERS='(\{.*\})'", log.read_text(encoding="utf-8", errors="replace"))
        if match:
            return process, match[1]
        time.sleep(0.25)
    process.kill()
    raise SystemExit("the provider did not start, see work/plans/provider.log")


def has_own_provider(source: Path) -> bool:
    return any('provider "aws"' in f.read_text(encoding="utf-8") for f in source.glob("*.tf"))


def copy_example(source: Path, folder: Path) -> None:
    for old in folder.glob("*.tf"):
        old.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    if not has_own_provider(source):
        shutil.copy(EXAMPLES / "provider.tf", folder)
    for file in source.glob("*.tf"):
        shutil.copy(file, folder)


def make(name: str, source: Path, env: dict[str, str]) -> dict[str, Any]:
    folder = WORK / name.replace("/", "-")
    if (source / "before").is_dir():
        # Applying takes up to 100 seconds, because the provider waits between its status checks.
        # The state is kept, and used again until the files in before/ change.
        marker = folder / "applied"
        if not marker.exists() or marker.read_text() != digest(source / "before"):
            shutil.rmtree(folder, ignore_errors=True)
            copy_example(source / "before", folder)
            terraform(folder, env, "init", "-input=false", "-no-color")
            terraform(folder, env, "apply", "-auto-approve", "-input=false", "-no-color")
            marker.write_text(digest(source / "before"))
        copy_example(source / "after", folder)
    else:
        copy_example(source, folder)
        if "module " in (folder / "main.tf").read_text(encoding="utf-8"):
            terraform(folder, env, "init", "-input=false", "-no-color")
    # Without a refresh the plan compares the files with the state only.
    terraform(folder, env, "plan", "-refresh=false", "-input=false", "-no-color", "-out=plan.tfplan")
    plan: dict[str, Any] = json.loads(terraform(folder, env, "show", "-json", "plan.tfplan"))
    # The time and the order of this list change on every run and say nothing about the infrastructure.
    plan.pop("timestamp", None)
    plan.pop("relevant_attributes", None)
    plan["planfare_example"] = {"name": name, "digest": digest(source)}
    return plan


def comparable(plan: dict[str, Any]) -> str:
    """Ids from the simulator are random, so they are numbered in order of appearance."""
    text = json.dumps(plan, sort_keys=True)
    seen: dict[str, str] = {}
    pattern = r"\b([a-z]+)-(?:[0-9a-f]{8,17})\b"
    return re.sub(pattern, lambda m: seen.setdefault(m[0], f"{m[1]}-{len(seen)}"), text)


def verdict(plan: dict[str, Any]) -> str:
    """What planfare says about a plan."""
    result = judge(parse(plan), load_table(), Config(), (), dt.date.min)
    return json.dumps(as_json(result))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="*", help="for example PF001/bad")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--check", action="store_true", help="compare with the stored plans, write nothing")
    args = parser.parse_args()

    chosen = {n: s for n, s in cases().items() if not args.names or n in args.names}
    if not args.all and not args.names:
        chosen = {n: s for n, s in chosen.items() if stored_digest(n) != digest(s)}
    if not chosen:
        print("every plan is up to date")
        return 0

    WORK.mkdir(parents=True, exist_ok=True)
    PLANS.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TF_REATTACH"))}
    env |= {"CHECKPOINT_DISABLE": "1", "AWS_EC2_METADATA_DISABLED": "true"}
    started = time.monotonic()
    moto, url = start_moto(env)
    env["AWS_ENDPOINT_URL"] = url
    different = []
    try:
        provider, attach = start_provider(env)
        env["TF_REATTACH_PROVIDERS"] = attach
        try:

            def timed(item: tuple[str, Path]) -> tuple[str, dict[str, Any], float]:
                begin = time.monotonic()
                return item[0], make(*item, env), time.monotonic() - begin

            # The provider keeps one configuration at a time. Examples that share provider.tf can run side by
            # side, an example with its own provider block has to run alone.
            alone = {n: s for n, s in chosen.items() if has_own_provider(s)}
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                results = [*pool.map(timed, [item for item in chosen.items() if item[0] not in alone])]
            results += [timed(item) for item in alone.items()]
            for name, plan, seconds in results:
                if args.check:
                    stored = json.loads(plan_file(name).read_text(encoding="utf-8"))
                    # The simulator gives an applied resource random addresses and names, so there the answer
                    # of planfare is compared. The other plans have to be equal in every field.
                    same = verdict if (chosen[name] / "before").is_dir() else comparable
                    if same(stored) != same(plan):
                        different.append(name)
                else:
                    text = json.dumps(plan, indent=1, sort_keys=True) + "\n"
                    plan_file(name).write_text(text, encoding="utf-8", newline="\n")
                changes = len(plan.get("resource_changes", []))
                print(f"{name}: {changes} resources, {seconds:.1f} s")
        finally:
            provider.kill()
    finally:
        moto.kill()
    print(f"{len(chosen)} plans in {time.monotonic() - started:.0f} s")
    if different:
        print(f"different from the stored plan: {', '.join(different)}")
    return 1 if different else 0


def stored_digest(name: str) -> str | None:
    file = plan_file(name)
    if not file.exists():
        return None
    digest_value: str = json.loads(file.read_text(encoding="utf-8"))["planfare_example"]["digest"]
    return digest_value


if __name__ == "__main__":
    raise SystemExit(main())
