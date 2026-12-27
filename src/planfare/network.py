"""The network in a plan: which subnet uses which route table, and where its routes lead."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from planfare.plan import Graph, Resource

Network4 = ipaddress.IPv4Network
EVERYWHERE = ("0.0.0.0/0", "::/0")

# Attribute of a route, the kind of target it names, the resource types, and how an id of that kind starts.
ROUTE_TARGETS = (
    ("nat_gateway_id", "nat", ("aws_nat_gateway",), "nat-"),
    ("gateway_id", "internet", ("aws_internet_gateway",), "igw-"),
    ("transit_gateway_id", "transit gateway", ("aws_ec2_transit_gateway",), "tgw-"),
    ("vpc_peering_connection_id", "peering", ("aws_vpc_peering_connection",), "pcx-"),
)


@dataclass(frozen=True)
class Route:
    destination: str
    kind: str  # nat, internet, transit gateway, peering, other
    target: Resource | None  # None when the target is not in the plan or not certain
    resource: Resource

    @property
    def everywhere(self) -> bool:
        return self.destination in EVERYWHERE


@dataclass(eq=False)
class RouteTable:
    resource: Resource
    vpc: Resource | None
    routes: list[Route] = field(default_factory=list)

    @property
    def name(self) -> str:
        # Terraform has no resource for the main table that AWS makes together with a VPC.
        is_vpc = self.resource.type == "aws_vpc"
        return f"the main route table of {self.resource.address}" if is_vpc else self.resource.address

    def default_route(self, kind: str) -> Route | None:
        return next((r for r in self.routes if r.everywhere and r.kind == kind), None)


@dataclass(eq=False)
class Subnet:
    resource: Resource
    vpc: Resource | None
    zone: str | None
    cidr: Network4 | None
    table: RouteTable | None  # None when the plan does not settle it


class Network:
    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self.tables = self._read_tables()
        self.loose_routes: list[Route] = []  # routes in a table that this plan does not name
        self._read_single_routes()
        self.main_tables = self._read_main_tables()
        self.subnets = self._read_subnets()

    def vpc_of(self, resource: Resource) -> Resource | None:
        links = self.graph.links(resource, "vpc_id", "aws_vpc")
        names = resource.names("vpc_id")
        if links.targets or not names or not all(name.startswith("local.") for name in names):
            return links.one
        # The plan never says what a local value holds. Popular modules keep the id of their only VPC in one.
        own = [vpc for vpc in self.graph.all("aws_vpc") if vpc.module == resource.module]
        return own[0] if len(own) == 1 else None

    def vpc_ranges(self, vpc: Resource) -> list[Network4]:
        """The IPv4 range of a VPC and the ranges added to it later."""
        texts = [vpc.get("cidr_block")]
        for extra in self.graph.all("aws_vpc_ipv4_cidr_block_association"):
            if self.vpc_of(extra) is vpc:
                texts.append(extra.get("cidr_block"))
        return [network for text in texts if (network := ipv4(text)) is not None]

    def tables_of(self, vpc: Resource) -> list[RouteTable]:
        return [table for table in self.tables.values() if table.vpc is vpc]

    def _read_tables(self) -> dict[str, RouteTable]:
        tables = {}
        for resource in self.graph.all("aws_route_table", "aws_default_route_table"):
            table = RouteTable(resource, self._vpc_of_table(resource))
            values = resource.get("route", [])
            unknown = resource.unknown.get("route")
            for index, entry in enumerate(values):
                hidden = unknown[index] if isinstance(unknown, list) and index < len(unknown) else {}
                table.routes.append(self._inline_route(resource, entry, hidden))
            tables[resource.address] = table
        return tables

    def _vpc_of_table(self, resource: Resource) -> Resource | None:
        if resource.type == "aws_route_table":
            return self.vpc_of(resource)
        known = resource.get("default_route_table_id")
        if known:
            owners = [v for v in self.graph.all("aws_vpc") if v.get("default_route_table_id") == known]
            return owners[0] if owners else None
        return self.graph.links(resource, "default_route_table_id", "aws_vpc").one

    def _inline_route(self, table: Resource, entry: dict[str, Any], hidden: dict[str, Any]) -> Route:
        destination = entry.get("cidr_block") or entry.get("ipv6_cidr_block") or ""
        for attribute, kind, types, prefix in ROUTE_TARGETS:
            value = entry.get(attribute)
            if value:
                known = Resource(table.address, "", "", None, (), {"x": value}, {})
                return self._known_route(known, "x", destination, kind, types, prefix, table)
            if hidden.get(attribute):
                # The plan lists the names used in all route blocks together. One gateway of this type settles it.
                found = self.graph.follow(table, table.names("route"), types)
                if not found.targets:
                    return Route(destination, "other", None, table)
                return Route(destination, kind, found.one, table)
        return Route(destination, "other", None, table)

    def _known_route(
        self,
        holder: Resource,
        attribute: str,
        destination: str,
        kind: str,
        types: tuple[str, ...],
        prefix: str,
        owner: Resource,
    ) -> Route:
        target = self.graph.links(holder, attribute, *types).one
        matches = target is not None or str(holder.values[attribute]).startswith(prefix)
        return Route(destination, kind if matches else "other", target, owner)

    def _read_single_routes(self) -> None:
        for resource in self.graph.all("aws_route"):
            destination = resource.get("destination_cidr_block") or resource.get("destination_ipv6_cidr_block") or ""
            route = Route(destination, "other", None, resource)
            for attribute, kind, types, prefix in ROUTE_TARGETS:
                if resource.get(attribute):
                    route = self._known_route(resource, attribute, destination, kind, types, prefix, resource)
                elif (links := self.graph.links(resource, attribute, *types)).targets:
                    route = Route(destination, kind, links.one, resource)
            table = self._table_of(resource)
            (table.routes if table else self.loose_routes).append(route)

    def _table_of(self, route: Resource) -> RouteTable | None:
        known = route.get("route_table_id")
        types = ("aws_route_table", "aws_default_route_table", "aws_vpc")
        owner = self.graph.links(route, "route_table_id", *types).one
        if owner is None and known:
            owner = next((v for v in self.graph.all("aws_vpc") if v.get("main_route_table_id") == known), None)
        if owner is None:
            return None
        if owner.type == "aws_vpc":  # aws_vpc.main.main_route_table_id
            adopted = [t for t in self.tables_of(owner) if t.resource.type == "aws_default_route_table"]
            return adopted[0] if adopted else self.tables.setdefault(owner.address, RouteTable(owner, owner))
        return self.tables[owner.address]

    def _read_main_tables(self) -> dict[str, RouteTable]:
        """The table that subnets without an association use, by VPC address."""
        found = {}
        for table in self.tables.values():
            if table.resource.type in ("aws_default_route_table", "aws_vpc") and table.vpc is not None:
                found[table.vpc.address] = table
        for resource in self.graph.all("aws_main_route_table_association"):
            vpc = self.graph.links(resource, "vpc_id", "aws_vpc").one
            chosen = self.graph.links(resource, "route_table_id", "aws_route_table").one
            if vpc is not None and chosen is not None:
                found[vpc.address] = self.tables[chosen.address]
        return found

    def _read_subnets(self) -> list[Subnet]:
        tables: dict[str, RouteTable | None] = {}
        uncertain = False
        for resource in self.graph.all("aws_route_table_association"):
            subnet = self.graph.links(resource, "subnet_id", "aws_subnet")
            chosen = self.graph.links(resource, "route_table_id", "aws_route_table").one
            if subnet.one is None:
                uncertain = uncertain or bool(subnet.targets) or subnet.incomplete
                continue
            tables[subnet.one.address] = self.tables[chosen.address] if chosen else None
        subnets = []
        for resource in self.graph.all("aws_subnet"):
            vpc = self.vpc_of(resource)
            if resource.address in tables:
                table = tables[resource.address]
            else:
                table = self.main_tables.get(vpc.address) if vpc is not None and not uncertain else None
            cidr = ipv4(resource.get("cidr_block"))
            subnets.append(Subnet(resource, vpc, resource.get("availability_zone"), cidr, table))
        return subnets


@dataclass(frozen=True)
class Opening:
    """Something a security group lets in."""

    resource: Resource  # the group or the separate rule
    group: str
    first_port: int
    last_port: int
    protocol: str
    sources: tuple[str, ...]


def openings(graph: Graph) -> Iterator[Opening]:
    for resource in graph.all("aws_security_group", "aws_default_security_group"):
        for rule in resource.get("ingress", []):
            sources = (*(rule.get("cidr_blocks") or []), *(rule.get("ipv6_cidr_blocks") or []))
            yield _opening(resource, resource, rule, rule.get("protocol"), sources)
    for resource in graph.all("aws_security_group_rule"):
        if resource.get("type") == "ingress":
            sources = (*resource.get("cidr_blocks", []), *resource.get("ipv6_cidr_blocks", []))
            group = graph.links(resource, "security_group_id", "aws_security_group").one
            yield _opening(resource, group, resource.values, resource.get("protocol"), sources)
    for resource in graph.all("aws_vpc_security_group_ingress_rule"):
        sources = tuple(x for x in (resource.get("cidr_ipv4"), resource.get("cidr_ipv6")) if x)
        group = graph.links(resource, "security_group_id", "aws_security_group").one
        yield _opening(resource, group, resource.values, resource.get("ip_protocol"), sources)


def _opening(
    resource: Resource, group: Resource | None, rule: dict[str, Any], protocol: Any, sources: tuple[str, ...]
) -> Opening:
    kind = {"6": "tcp", "17": "udp", "all": "-1"}.get(str(protocol).lower(), str(protocol).lower())
    first, last = rule.get("from_port"), rule.get("to_port")
    if kind == "-1" or first is None or last is None:
        first, last = 0, 65535
    name = group.address if group else resource.address
    return Opening(resource, name, int(first), int(last), kind, sources)


def ipv4(text: Any) -> Network4 | None:
    try:
        return ipaddress.IPv4Network(text, strict=False) if isinstance(text, str) else None
    except ValueError:
        return None


def covers_everyone(sources: tuple[str, ...]) -> bool:
    """True for 0.0.0.0/0 and ::/0, also when they are written as two or more halves."""
    v4, v6 = [], []
    for text in sources:
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError:
            continue
        if isinstance(network, ipaddress.IPv4Network):
            v4.append(network)
        else:
            v6.append(network)
    return any(n.prefixlen == 0 for n in ipaddress.collapse_addresses(v4)) or any(
        n.prefixlen == 0 for n in ipaddress.collapse_addresses(v6)
    )
