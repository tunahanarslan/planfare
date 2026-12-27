"""Builds src/planfare/data/prices.csv from the public AWS price list. No AWS account is needed.

    uv run python tools/fetch_prices.py            # all regions, reads about 900 MB, stores a few KB
    uv run python tools/fetch_prices.py --check    # compares the live prices with the file, writes nothing

The EC2 file is about 300 MB per region, so it is read as a stream and only matching lines are kept.
Every price must match exactly one line of the AWS file. None or two is an error, never a guess.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

BASE = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws"
RAW = Path(__file__).resolve().parent.parent / "work" / "prices"  # the matching AWS lines, for debugging
OUT = Path(__file__).resolve().parent.parent / "src" / "planfare" / "data" / "prices.csv"
COLUMNS = ["region", "key", "usd", "unit", "description", "sku", "effective", "source", "checked"]

# The price list puts a short code in front of every usage type. In us-east-1 only some files do that.
REGIONS = {"us-east-1": ("", "USE1-"), "eu-central-1": ("EUC1-",), "eu-west-1": ("EU-",)}

INSTANCES = [f"{family}.{size}" for family in ("t3", "t4g") for size in ("micro", "small", "medium", "large")]
INSTANCES += ["m5.large", "m6i.large", "m6i.xlarge", "m7g.large", "m7g.xlarge"]
INSTANCES += ["c6i.large", "c7g.large", "r6i.large", "r7g.large"]
DB_CLASSES = [f"db.{family}.{size}" for family in ("t3", "t4g") for size in ("micro", "small", "medium")]
DB_CLASSES += ["db.m6g.large", "db.m7g.large", "db.r6g.large", "db.r7g.large"]
DB_ENGINES = {"mysql": "CreateDBInstance:0002", "postgres": "CreateDBInstance:0014"}


@dataclass(frozen=True)
class Want:
    """One line we need from a price file."""

    key: str
    usage: str
    operation: str | None = None
    extra: tuple[tuple[str, str], ...] = ()


def wants() -> dict[str, list[Want]]:
    vpc = [
        Want("public_ipv4.hour", "PublicIPv4:InUseAddress"),
        Want("public_ipv4_idle.hour", "PublicIPv4:IdleAddress"),
        Want("vpc_endpoint_interface.hour", "VpcEndpoint-Hours", "VpcEndpoint"),
        Want("vpc_endpoint_interface.gb", "VpcEndpoint-Bytes", "VpcEndpoint"),
        Want("transit_gateway_attachment.hour", "TransitGateway-Hours", "TransitGatewayVPC"),
        Want("transit_gateway_attachment.gb", "TransitGateway-Bytes", "TransitGatewayVPC"),
    ]
    elb = [
        Want("lb.application.hour", "LoadBalancerUsage", "LoadBalancing:Application"),
        Want("lb.application.lcu_hour", "LCUUsage", "LoadBalancing:Application"),
        Want("lb.network.hour", "LoadBalancerUsage", "LoadBalancing:Network"),
        Want("lb.network.lcu_hour", "LCUUsage", "LoadBalancing:Network"),
        Want("lb.classic.hour", "LoadBalancerUsage", "LoadBalancing"),
        Want("lb.classic.gb", "DataProcessing-Bytes", "LoadBalancing"),
    ]
    ec2 = [
        Want("nat_gateway.hour", "NatGateway-Hours", "NatGateway"),
        Want("nat_gateway.gb", "NatGateway-Bytes", "NatGateway"),
        Want("data_transfer.cross_az.gb", "DataTransfer-Regional-Bytes", ""),
        Want("ebs.gp2.gb_month", "EBS:VolumeUsage.gp2"),
        Want("ebs.gp3.gb_month", "EBS:VolumeUsage.gp3"),
        Want("ebs.gp3.iops_month", "EBS:VolumeP-IOPS.gp3"),
        Want("ebs.gp3.gibps_month", "EBS:VolumeP-Throughput.gp3"),
        Want("ebs.st1.gb_month", "EBS:VolumeUsage.st1"),
        Want("ebs.sc1.gb_month", "EBS:VolumeUsage.sc1"),
    ]
    for name in INSTANCES:
        shared = (("Tenancy", "Shared"), ("Pre Installed S/W", "NA"), ("CapacityStatus", "Used"))
        ec2.append(Want(f"ec2.linux.{name}.hour", f"BoxUsage:{name}", "RunInstances", shared))
    rds = []
    for engine, operation in DB_ENGINES.items():
        for kind in ("gp2", "gp3"):
            single, multi = f"RDS:{kind.upper()}-Storage", f"RDS:Multi-AZ-{kind.upper()}-Storage"
            rds.append(Want(f"rds.{engine}.single_az.{kind}.gb_month", single, operation))
            rds.append(Want(f"rds.{engine}.multi_az.{kind}.gb_month", multi, operation))
        for name in DB_CLASSES:
            rds.append(Want(f"rds.{engine}.single_az.{name}.hour", f"InstanceUsage:{name}", operation))
            rds.append(Want(f"rds.{engine}.multi_az.{name}.hour", f"Multi-AZUsage:{name}", operation))
    return {"AmazonVPC": vpc, "AWSELB": elb, "AmazonEC2": ec2, "AmazonRDS": rds}


def stream_lines(url: str) -> Iterator[bytes]:
    """Yields the lines of a large file. A broken connection continues where it stopped."""
    done, rest, failures = 0, b"", 0
    while True:
        request = urllib.request.Request(url, headers={"Range": f"bytes={done}-"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (fixed https address)
                size = int(response.headers["Content-Range"].rsplit("/", 1)[1])
                while chunk := response.read(1 << 20):
                    done += len(chunk)
                    lines = (rest + chunk).split(b"\n")
                    rest = lines.pop()
                    yield from lines
        except OSError as error:
            failures += 1
            if failures > 5:
                raise
            print(f"{url}: {error}, continuing at byte {done}", file=sys.stderr)
            continue
        if done >= size:
            break
    if rest:
        yield rest


def read_offer(service: str, region: str, wanted: list[Want]) -> list[dict[str, str]]:
    prefixes = REGIONS[region]
    usages = {prefix + want.usage for want in wanted for prefix in prefixes}
    # A cheap test on the raw bytes first: parsing a million lines as CSV would take minutes.
    needles = [f'"{usage}"'.encode() for usage in usages]
    with urllib.request.urlopen(f"{BASE}/{service}/current/{region}/index.json", timeout=60) as response:
        version = re.search(rb'"version"\s*:\s*"(\d+)"', response.read(2000))
    if version is None:
        raise SystemExit(f"{service} {region}: no version in the AWS file")
    # The address with the version in it never changes, so a price can be checked again later.
    source = f"{BASE}/{service}/{version[1].decode()}/{region}/index.csv"
    lines = stream_lines(source)
    head = [next(lines).decode() for _ in range(6)]
    names = next(csv.reader([head[5]]))
    kept: list[dict[str, str]] = []
    for line in lines:
        if b'"OnDemand"' in line and any(needle in line for needle in needles):
            row = dict(zip(names, next(csv.reader([line.decode()])), strict=True))
            if row["TermType"] == "OnDemand":
                kept.append(row)
    RAW.mkdir(parents=True, exist_ok=True)
    with (RAW / f"{service}-{region}.csv").open("w", encoding="utf-8", newline="") as file:
        raw = csv.DictWriter(file, names)
        raw.writeheader()
        raw.writerows(kept)

    rows: list[dict[str, str]] = []
    problems = []
    for want in wanted:
        found = [
            row
            for row in kept
            if row["usageType"] in [prefix + want.usage for prefix in prefixes]
            and row["StartingRange"] == "0"
            and (want.operation is None or row["operation"] == want.operation)
            and all(row[name] == value for name, value in want.extra)
        ]
        if len(found) != 1:
            seen = [
                (row["usageType"], row["operation"], row["PriceDescription"])
                for row in kept
                if row["usageType"].endswith(want.usage)
            ]
            problems.append(f"{service} {region} {want.key}: {len(found)} lines match, candidates {seen[:6]}")
            continue
        row = found[0]
        if row["Currency"] != "USD":
            problems.append(f"{want.key}: currency is {row['Currency']}")
        rows.append(
            {
                "region": region,
                "key": want.key,
                "usd": row["PricePerUnit"].rstrip("0").rstrip("."),
                "unit": row["Unit"],
                "description": row["PriceDescription"],
                "sku": row["SKU"],
                "effective": row["EffectiveDate"],
                "source": source,
                "checked": dt.date.today().isoformat(),
            }
        )
    if problems:
        raise SystemExit("\n".join(problems))
    print(f"{service} {region}: {len(rows)} prices, AWS file version {version[1].decode()}", file=sys.stderr)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="compare with the file, write nothing")
    parser.add_argument("--region", action="append", choices=list(REGIONS))
    args = parser.parse_args()
    jobs = [(s, r, w) for r in args.region or REGIONS for s, w in wants().items()]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = [pool.submit(read_offer, *job) for job in jobs]
    errors = [str(future.exception()) for future in futures if future.exception()]
    if errors:
        raise SystemExit("\n".join(errors))
    parts = [future.result() for future in futures]
    rows = sorted((row for part in parts for row in part), key=lambda row: (row["region"], row["key"]))

    if args.check:
        with OUT.open(encoding="utf-8", newline="") as file:
            old = {(row["region"], row["key"]): row["usd"] for row in csv.DictReader(file)}
        changed = [r for r in rows if old.get((r["region"], r["key"])) != r["usd"]]
        for row in changed:
            print(f"{row['region']} {row['key']}: {old.get((row['region'], row['key']))} -> {row['usd']}")
        print(f"{len(rows)} prices checked, {len(changed)} changed")
        return 1 if changed else 0

    with OUT.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} prices written to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
