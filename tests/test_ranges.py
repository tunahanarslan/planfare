"""Random input for everything that computes with address ranges."""

from __future__ import annotations

import ipaddress

from conftest import small_plan
from hypothesis import given
from hypothesis import strategies as st

from planfare.network import covers_everyone
from planfare.prices import load_table
from planfare.rules import Settings, review

TABLE = load_table()


@st.composite
def ranges(draw: st.DrawFn) -> str:
    """A range that a VPC may have, close enough to others to overlap often."""
    length = draw(st.integers(16, 28))
    block = draw(st.integers(0, 2 ** (length - 14) - 1))  # inside 10.0.0.0/14
    return f"{ipaddress.IPv4Address((10 << 24) + (block << (32 - length)))}/{length}"


def first_and_last(text: str) -> tuple[int, int]:
    """Computed with plain integers, without the library that the rule uses."""
    address, length = text.split("/")
    a, b, c, d = (int(part) for part in address.split("."))
    first = (a << 24) + (b << 16) + (c << 8) + d
    return first, first + 2 ** (32 - int(length)) - 1


def overlap(one: str, two: str) -> bool:
    (a, b), (c, d) = first_and_last(one), first_and_last(two)
    return a <= d and c <= b


def rules_found(resources: list[tuple[str, dict[str, object]]]) -> list[str]:
    return [f.rule for f in review(small_plan(resources), TABLE, lambda _: None, Settings()).new]


@given(ranges(), ranges())
def test_peering_overlap(one: str, two: str) -> None:
    found = rules_found(
        [
            ("aws_vpc.a", {"cidr_block": one}),
            ("aws_vpc.b", {"cidr_block": two}),
            ("aws_vpc_peering_connection.ab", {"vpc_id": "aws_vpc.a", "peer_vpc_id": "aws_vpc.b"}),
        ]
    )
    assert ("PF003" in found) == overlap(one, two)


@given(st.lists(ranges(), min_size=2, max_size=5))
def test_transit_gateway_overlap_of_any_pair(blocks: list[str]) -> None:
    resources: list[tuple[str, dict[str, object]]] = [("aws_ec2_transit_gateway.hub", {})]
    for index, block in enumerate(blocks):
        vpc, hub = f"aws_vpc.v{index}", "aws_ec2_transit_gateway.hub"
        resources.append((vpc, {"cidr_block": block}))
        attachment = {"vpc_id": vpc, "transit_gateway_id": hub, "subnet_ids": []}
        resources.append((f"aws_ec2_transit_gateway_vpc_attachment.a{index}", attachment))
    pairs = [(a, b) for i, a in enumerate(blocks) for b in blocks[i + 1 :] if overlap(a, b)]
    assert rules_found(resources).count("PF003") == len(pairs)


@given(ranges(), ranges(), ranges())
def test_added_range_counts_too(first: str, added: str, other: str) -> None:
    found = rules_found(
        [
            ("aws_vpc.a", {"cidr_block": first}),
            ("aws_vpc_ipv4_cidr_block_association.a2", {"vpc_id": "aws_vpc.a", "cidr_block": added}),
            ("aws_vpc.b", {"cidr_block": other}),
            ("aws_vpc_peering_connection.ab", {"vpc_id": "aws_vpc.a", "peer_vpc_id": "aws_vpc.b"}),
        ]
    )
    assert ("PF003" in found) == (overlap(first, other) or overlap(added, other))


def split(network: ipaddress.IPv4Network, choices: list[int]) -> list[ipaddress.IPv4Network]:
    parts = [network]
    for choice in choices:
        piece = parts.pop(choice % len(parts))
        parts += list(piece.subnets()) if piece.prefixlen < 32 else [piece]
    return parts


@given(st.lists(st.integers(0, 50), max_size=12), st.data())
def test_the_whole_internet_in_pieces(choices: list[int], data: st.DataObject) -> None:
    parts = [str(part) for part in split(ipaddress.IPv4Network("0.0.0.0/0"), choices)]
    assert covers_everyone(tuple(parts))
    missing = data.draw(st.integers(0, len(parts) - 1))
    assert not covers_everyone(tuple(parts[:missing] + parts[missing + 1 :]))


@given(st.integers(16, 28), st.integers(1, 40))
def test_subnet_limit(length: int, servers: int) -> None:
    resources: list[tuple[str, dict[str, object]]] = [("aws_subnet.s", {"cidr_block": f"10.0.0.0/{length}"})]
    resources += [
        (f"aws_instance.i{n}", {"subnet_id": "aws_subnet.s", "instance_type": "t3.micro"}) for n in range(servers)
    ]
    usable = 2 ** (32 - length) - 5
    assert ("PF007" in rules_found(resources)) == (servers / usable >= 0.8)
