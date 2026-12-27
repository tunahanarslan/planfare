"""The network rules. Each finding says what is wrong, what it costs and how to fix it."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations

from planfare.cost import HOURS, Calculator, NoPrice, Usage
from planfare.network import Network, RouteTable, covers_everyone, openings
from planfare.plan import Graph, Links, Plan, Resource
from planfare.prices import PriceTable

SEVERITIES = ("low", "medium", "high")
ADMIN_PORTS = {22: "SSH", 3389: "remote desktop"}
DATABASE_PORTS = {
    1433: "SQL Server",
    1521: "Oracle",
    3306: "MySQL",
    5432: "PostgreSQL",
    6379: "Redis",
    27017: "MongoDB",
}
AWS_KEEPS = 5  # addresses per subnet
LOAD_BALANCER_NEEDS = 8  # free addresses per subnet
THOUSAND = Decimal(1000)


@dataclass(frozen=True)
class Settings:
    cost_tag: str = "CostCenter"
    subnet_percent: int = 80


@dataclass(frozen=True)
class Finding:
    rule: str
    resource: str  # the address a reader should open first
    text: str
    # What exactly is wrong. A finding is new when one of these was not there before the change.
    parts: frozenset[str]


@dataclass(frozen=True)
class NotChecked:
    """A place where a rule cannot decide, so that silence does not look like approval."""

    rule: str
    text: str


@dataclass(frozen=True)
class Context:
    graph: Graph
    network: Network
    costs: Calculator
    settings: Settings

    def usd(self, resource: Resource, key: str) -> Decimal | None:
        try:
            return self.costs.price(resource, key).usd
        except NoPrice:
            return None


Result = Iterator[Finding | NotChecked]


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    title: str
    severity: str
    check: Callable[[Context], Result]


def nat_without_gateway_endpoint(context: Context) -> Result:
    graph = context.graph
    using_nat: dict[str, list[RouteTable]] = {}
    for table in context.network.tables.values():
        if table.default_route("nat") is None:
            continue
        if table.vpc is None:
            yield NotChecked("PF001", f"{table.resource.address}: its VPC is not in this plan")
        else:
            using_nat.setdefault(table.vpc.address, []).append(table)
    for vpc, tables in using_nat.items():
        gaps: dict[str, list[RouteTable]] = {}
        present = set()
        for service, name in (("S3", "s3"), ("DynamoDB", "dynamodb")):
            endpoints = [
                e
                for e in graph.all("aws_vpc_endpoint")
                if e.get("vpc_endpoint_type", "Gateway") == "Gateway"
                and str(e.get("service_name", "")).endswith(f".{name}")
                and (owner := context.network.vpc_of(e)) is not None
                and owner.address == vpc
            ]
            holders = [(e, "route_table_ids") for e in endpoints]
            for item in graph.all("aws_vpc_endpoint_route_table_association"):
                if any(e in endpoints for e in graph.links(item, "vpc_endpoint_id", "aws_vpc_endpoint").targets):
                    holders.append((item, "route_table_id"))
            links = [
                graph.links(r, attribute, "aws_route_table", "aws_default_route_table", "aws_vpc")
                for r, attribute in holders
            ]
            attached = {target.address for link in links for target in link.targets}
            missing = [t for t in tables if t.resource.address not in attached]
            if any(_unsettled(*holder, link) for holder, link in zip(holders, links, strict=True)) and missing:
                yield NotChecked("PF001", f"{vpc}: the plan does not say which route tables use the {service} endpoint")
                continue
            if endpoints:
                present.add(service)
            if missing:
                gaps[service] = missing
        if not gaps:
            continue
        nat = tables[0].default_route("nat")
        assert nat is not None
        per_gb = context.usd(tables[0].resource, "nat_gateway.gb")
        cost = (
            f"Every GB costs {unit_price(per_gb)} in NAT processing, so 1,000 GB a month is {money(per_gb * THOUSAND)}."
            if per_gb is not None
            else "NAT processing is billed per GB. The price for this region is not in the table."
        )
        absent = [service for service in gaps if service not in present]
        problems = []
        if absent:
            problems.append(f"{vpc} has no gateway endpoint for {' and '.join(absent)}")
        for service in gaps:
            if service in present:
                problems.append(f"the {service} endpoint is not attached to {_names(gaps[service])}")
        affected = list(dict.fromkeys(table for group in gaps.values() for table in group))
        steps = []
        if absent:
            steps.append(
                f"Add an aws_vpc_endpoint of type Gateway for {' and '.join(absent)} and list {_names(affected)} in "
                f"route_table_ids."
            )
        steps += [f"Add {_names(gaps[s])} to route_table_ids of the {s} endpoint." for s in gaps if s in present]
        yield Finding(
            "PF001",
            affected[0].resource.address,
            f"{_names(affected)} {'sends' if len(affected) == 1 else 'send'} traffic for {' and '.join(gaps)} through "
            f"a NAT gateway, because {' and '.join(problems)}. {cost} A gateway endpoint has no charge. "
            f"{' '.join(steps)}",
            frozenset(f"{service} {t.resource.address}" for service, group in gaps.items() for t in group),
        )


def nat_in_other_zone(context: Context) -> Result:
    zones = {s.resource.address: s.zone for s in context.network.subnets}
    crossing: dict[str, list[tuple[str, str]]] = {}
    gateways: dict[str, tuple[Resource, str]] = {}
    for subnet in context.network.subnets:
        route = subnet.table.default_route("nat") if subnet.table else None
        if route is None:
            continue
        gateway = route.target
        if gateway is None or subnet.zone is None:
            yield NotChecked("PF002", f"{subnet.resource.address}: the plan does not say which zone or NAT it uses")
            continue
        if gateway.get("availability_mode") == "regional":
            continue
        home = context.graph.links(gateway, "subnet_id", "aws_subnet").one
        zone = zones.get(home.address) if home else None
        if zone is None:
            yield NotChecked("PF002", f"{gateway.address}: the plan does not say which zone it is in")
        elif zone != subnet.zone:
            gateways[gateway.address] = (gateway, zone)
            crossing.setdefault(gateway.address, []).append((subnet.resource.address, subnet.zone))
    for address, subnets in crossing.items():
        gateway, zone = gateways[address]
        others = sorted({z for _, z in subnets})
        names = [name for name, _ in subnets]
        one_side = context.usd(gateway, "data_transfer.cross_az.gb")
        hour, ip = context.usd(gateway, "nat_gateway.hour"), context.usd(gateway, "public_ipv4.hour")
        if one_side is not None and hour is not None and ip is not None:
            both = one_side * 2
            another = (hour + ip) * HOURS
            even = math.ceil(another / both)
            cost = (
                f"Traffic between zones costs {unit_price(one_side)} per GB on each side, so 1,000 GB a month adds "
                f"{money(both * THOUSAND)}."
            )
            fix = (
                f"One more NAT gateway with its address costs {money(another)} a month, so on cost alone it pays "
                f"off above {even:,} GB a month per zone."
            )
        else:
            cost = "Traffic between zones is billed per GB on both sides."
            fix = "The prices for this region are not in the table, so compare them before you decide."
        yield Finding(
            "PF002",
            address,
            f"{address} is in {zone}, but {_join(names)} in {_join(others)} {'uses' if len(names) == 1 else 'use'} "
            f"it. {cost} When {zone} fails, {'that subnet loses' if len(names) == 1 else 'those subnets lose'} the "
            f"internet too. Put a NAT gateway and a route "
            f"table in every zone. {fix}",
            frozenset(names),
        )


def overlapping_ranges(context: Context) -> Result:
    graph, network = context.graph, context.network
    pairs: list[tuple[Resource, Resource, Resource]] = []
    for peering in graph.all("aws_vpc_peering_connection"):
        one = graph.links(peering, "vpc_id", "aws_vpc").one
        two = graph.links(peering, "peer_vpc_id", "aws_vpc").one
        if one is None or two is None:
            yield NotChecked("PF003", f"{peering.address}: one of the two VPCs is not in this plan")
        else:
            pairs.append((peering, one, two))
    hubs: dict[str, list[tuple[Resource, Resource]]] = {}
    for attachment in graph.all("aws_ec2_transit_gateway_vpc_attachment"):
        vpc = graph.links(attachment, "vpc_id", "aws_vpc").one
        hub = graph.links(attachment, "transit_gateway_id", "aws_ec2_transit_gateway").one
        name = hub.address if hub else attachment.get("transit_gateway_id")
        if vpc is None or not name:
            yield NotChecked("PF003", f"{attachment.address}: its VPC or transit gateway is not in this plan")
        else:
            hubs.setdefault(name, []).append((attachment, vpc))
    for members in hubs.values():
        pairs += [(b[0], a[1], b[1]) for a, b in combinations(members, 2) if a[1] is not b[1]]
    for link, one, two in pairs:
        clash = [(a, b) for a in network.vpc_ranges(one) for b in network.vpc_ranges(two) if a.overlaps(b)]
        if not clash:
            continue
        a, b = clash[0]
        if link.type == "aws_vpc_peering_connection":
            effect = "AWS refuses a peering between overlapping ranges, so the apply stops half way."
        else:
            effect = (
                "The transit gateway accepts both, but it does not learn the routes of the second one, so part of "
                "the traffic goes nowhere."
            )
        yield Finding(
            "PF003",
            link.address,
            f"{link.address} connects {one.address} ({a}) and {two.address} ({b}), and these ranges overlap. "
            f"{effect} The overlap has no charge of its own. The cost comes later, because a VPC keeps its first "
            f"range for life and moving means building a new one. Give {two.address} a range that no connected "
            f"network uses before anything runs in it.",
            frozenset(f"{x} {y}" for x, y in clash),
        )


def private_subnet_is_public(context: Context) -> Result:
    for subnet in context.network.subnets:
        if not (_says_private(subnet.resource.name) or _says_private(subnet.resource.display_name)):
            continue
        if subnet.table is None:
            if subnet.vpc is None or context.network.main_tables.get(subnet.vpc.address) is not None:
                yield NotChecked("PF004", f"{subnet.resource.address}: the plan does not say which route table it uses")
            continue
        route = subnet.table.default_route("internet")
        if route is None:
            continue
        ip = context.usd(subnet.resource, "public_ipv4.hour")
        if route.destination == "::/0":
            charge = "The route has no charge."
            fix = "Use an aws_egress_only_internet_gateway as the target, which lets traffic out and not in"
        else:
            charge = (
                f"The route has no charge, and every public address costs {money(ip * HOURS)} a month."
                if ip is not None
                else "The route has no charge."
            )
            fix = "Point the route to a NAT gateway"
        yield Finding(
            "PF004",
            subnet.resource.address,
            f"{subnet.resource.address} is called private, but {subnet.table.name} sends "
            f"{route.destination} to an internet gateway, which makes it a public subnet. A server that gets a "
            f"public address here can be reached from outside. {charge} {fix}, or rename the subnet if it is meant "
            f"to be public.",
            frozenset({route.destination}),
        )


def port_open_to_everyone(context: Context) -> Result:
    for opening in openings(context.graph):
        if opening.protocol not in ("tcp", "-1") or not covers_everyone(opening.sources):
            continue
        ports = {**ADMIN_PORTS, **DATABASE_PORTS}
        hit = {p: name for p, name in ports.items() if opening.first_port <= p <= opening.last_port}
        if not hit:
            continue
        if opening.protocol == "-1":
            what = "lets in every protocol and port from everywhere, SSH and databases included"
        elif opening.first_port == opening.last_port:
            what = f"opens port {opening.first_port} ({hit[opening.first_port]}) to everyone"
        else:
            named = _join([f"{port} ({name})" for port, name in hit.items()])
            what = f"opens ports {opening.first_port} to {opening.last_port} to everyone, which includes {named}"
        advice = []
        if any(p in ADMIN_PORTS for p in hit):
            advice.append("For logins allow only your own range, or use Session Manager, which needs no open port.")
        if any(p in DATABASE_PORTS for p in hit):
            advice.append("For a database allow only the security group of the application.")
        sources = _join(sorted(s for s in opening.sources if covers_everyone((s,))) or sorted(opening.sources))
        yield Finding(
            "PF005",
            opening.resource.address,
            f"{opening.resource.address} {what} ({sources}). It adds nothing to the bill, the cost is the risk: "
            f"anyone on the internet can try to log in. {' '.join(advice)}",
            frozenset({f"{opening.protocol} {opening.first_port} {opening.last_port} {sources}"}),
        )


def acl_allows_everything(context: Context) -> Result:
    graph = context.graph
    entries: dict[str, list[tuple[int, str, str, str]]] = {}
    for acl in graph.all("aws_network_acl"):
        entries[acl.address] = [
            (
                int(r.get("rule_no") or 0),
                str(r.get("action")),
                str(r.get("protocol")),
                str(r.get("cidr_block")),
            )
            for r in acl.get("ingress", [])
        ]
    for rule in graph.all("aws_network_acl_rule"):
        owner = graph.links(rule, "network_acl_id", "aws_network_acl").one
        if owner is not None and rule.get("egress") is not True:
            entries[owner.address].append(
                (
                    int(rule.get("rule_number") or 0),
                    str(rule.get("rule_action")),
                    str(rule.get("protocol")),
                    str(rule.get("cidr_block")),
                )
            )
    for address, rules in entries.items():
        for number, action, protocol, source in sorted(rules):
            if action.lower() == "deny":
                break
            if protocol in ("-1", "all") and source == "0.0.0.0/0":
                yield Finding(
                    "PF006",
                    address,
                    f"Rule {number} of {address} allows every protocol from every address, and no deny rule has a "
                    f"lower number. The list filters nothing, so the security groups are the only protection. A "
                    f"network ACL has no charge. Allow only the ports these subnets need, or delete the list and "
                    f"use the default one, which does the same.",
                    frozenset({"allows everything"}),
                )
                break


def subnet_almost_full(context: Context) -> Result:
    graph = context.graph
    needs: dict[str, int] = {}

    def add(links: Links, count: int) -> None:
        for target in links.targets:
            needs[target.address] = needs.get(target.address, 0) + count

    for resource in graph.all("aws_instance", "aws_nat_gateway"):
        add(graph.links(resource, "subnet_id", "aws_subnet"), 1)
    for resource in graph.all("aws_network_interface"):
        add(graph.links(resource, "subnet_id", "aws_subnet"), max(1, len(resource.get("private_ips", []))))
    for resource in graph.all("aws_vpc_endpoint", "aws_ec2_transit_gateway_vpc_attachment"):
        add(graph.links(resource, "subnet_ids", "aws_subnet"), 1)
    for resource in graph.all("aws_lb", "aws_elb"):
        add(graph.links(resource, "subnets", "aws_subnet"), LOAD_BALANCER_NEEDS)
    for resource in graph.all("aws_autoscaling_group"):
        links = graph.links(resource, "vpc_zone_identifier", "aws_subnet")
        if links.targets:
            add(links, math.ceil(int(resource.get("max_size", 0)) / len(links.targets)))

    for subnet in context.network.subnets:
        needed = needs.get(subnet.resource.address, 0)
        if subnet.cidr is None or not needed:
            continue
        usable = max(subnet.cidr.num_addresses - AWS_KEEPS, 0)
        if needed * 100 < usable * context.settings.subnet_percent:
            continue
        larger = max(subnet.cidr.prefixlen - 4, 16)
        room = 2 ** (32 - larger) - AWS_KEEPS
        state = "more than it has" if needed > usable else f"{needed * 100 // usable}% of them"
        yield Finding(
            "PF007",
            subnet.resource.address,
            f"{subnet.resource.address} ({subnet.cidr}) has {usable} usable addresses, because AWS keeps "
            f"{AWS_KEEPS} in every subnet. The resources in this plan need {needed}, which is {state} (a load "
            f"balancer counts as {LOAD_BALANCER_NEEDS}). When a subnet is full, nothing new starts in it. A "
            f"private address has no charge, but the range of a subnet cannot be changed later. Use a larger range "
            f"now, for example a /{larger} with {room:,} usable addresses.",
            frozenset({"almost full"}),
        )


def missing_cost_tag(context: Context) -> Result:
    tag = context.settings.cost_tag
    if not tag:
        return
    missing: list[str] = []
    total = Decimal(0)
    for resource in context.graph.resources.values():
        cost = context.costs.cost(resource)
        if not (cost.items or cost.traffic):
            continue
        tags = resource.values.get("tags_all")
        if tags is None:
            tags = resource.get("tags", {})
        # Without any tag the provider reports tags_all as unknown, although nothing is going to be there.
        hidden = resource.is_unknown("tags") or (resource.is_unknown("tags_all") and context.graph.default_tags)
        if hidden and not tags.get(tag):
            yield NotChecked("PF008", f"{resource.address}: its tags are only known after the apply")
            continue
        if not tags.get(tag):
            missing.append(resource.address)
            total += cost.monthly
    if missing:
        noun = "resource that costs money has" if len(missing) == 1 else "resources that cost money have"
        yield Finding(
            "PF008",
            missing[0],
            f"{len(missing)} {noun} no {tag} tag: {_join(missing)}. Together they cost {money(total)} a month "
            f"without traffic, and the bill cannot show who spends it. Set {tag} in default_tags of the AWS "
            f"provider, which covers every resource at once, and activate the tag in the billing console.",
            frozenset(missing),
        )


def connection_without_route(context: Context) -> Result:
    graph, network = context.graph, context.network

    def reaches(vpc: Resource, kind: str, target: Resource) -> bool | None:
        """None when a route exists but the plan does not say where it leads."""
        answer: bool | None = False
        if any(route.kind == kind and route.target in (target, None) for route in network.loose_routes):
            answer = None
        for table in network.tables_of(vpc):
            for route in table.routes:
                if route.kind == kind and route.target is target:
                    return True
                if route.kind == kind and route.target is None:
                    answer = None
        return answer

    for peering in graph.all("aws_vpc_peering_connection"):
        one = graph.links(peering, "vpc_id", "aws_vpc").one
        two = graph.links(peering, "peer_vpc_id", "aws_vpc").one
        if one is None or two is None:
            yield NotChecked("PF009", f"{peering.address}: one of the two VPCs is not in this plan")
            continue
        state = {v.address: reaches(v, "peering", peering) for v in (one, two)}
        if None in state.values():
            yield NotChecked("PF009", f"{peering.address}: the plan does not say where one of the routes leads")
            continue
        silent = [v for v in (one, two) if not state[v.address]]
        if not silent:
            continue
        ranges = {one.address: network.vpc_ranges(two), two.address: network.vpc_ranges(one)}
        todo = _join(
            [f"to {ranges[v.address][0]} in a route table of {v.address}" for v in silent if ranges[v.address]]
        )
        gb = context.usd(peering, "data_transfer.cross_az.gb")
        price = (
            f"traffic between zones costs {unit_price(gb)} per GB on each side"
            if gb is not None
            else "traffic between zones does"
        )
        yield Finding(
            "PF009",
            peering.address,
            f"{peering.address} connects two VPCs, but {_join([v.address for v in silent])} "
            f"{'has' if len(silent) == 1 else 'have'} no route to it. Packets need a way there and a way back, so "
            f"no connection works. The peering itself has no charge, {price}. Add an aws_route {todo}, with "
            f"vpc_peering_connection_id as the target.",
            frozenset(v.address for v in silent),
        )

    for attachment in graph.all("aws_ec2_transit_gateway_vpc_attachment"):
        vpc = graph.links(attachment, "vpc_id", "aws_vpc").one
        hub = graph.links(attachment, "transit_gateway_id", "aws_ec2_transit_gateway").one
        if vpc is None or hub is None:
            yield NotChecked("PF009", f"{attachment.address}: its VPC or transit gateway is not in this plan")
            continue
        answer = reaches(vpc, "transit gateway", hub)
        if answer is None:
            yield NotChecked("PF009", f"{attachment.address}: the plan does not say where one of the routes leads")
        elif not answer:
            hour = context.usd(attachment, "transit_gateway_attachment.hour")
            price = f"costs {money(hour * HOURS)} a month" if hour is not None else "is billed every hour"
            yield Finding(
                "PF009",
                attachment.address,
                f"{attachment.address} {price}, but no route table of {vpc.address} sends traffic to "
                f"{hub.address}, so nothing can use it. Add an aws_route with transit_gateway_id as the target, or "
                f"remove the attachment.",
                frozenset({vpc.address}),
            )


def idle_public_address(context: Context) -> Result:
    graph = context.graph
    used: set[str] = set()
    uncertain = ""
    for resource, attribute in [
        *((r, "allocation_id") for r in graph.all("aws_nat_gateway", "aws_eip_association")),
        *((r, "secondary_allocation_ids") for r in graph.all("aws_nat_gateway")),
        *((r, "subnet_mapping") for r in graph.all("aws_lb")),
    ]:
        if attribute == "subnet_mapping":
            for mapping in resource.get("subnet_mapping", []):
                used.add(str(mapping.get("allocation_id") or ""))
            links = graph.follow(resource, resource.names(attribute), ("aws_eip",))
        else:
            links = graph.links(resource, attribute, "aws_eip")
        used |= {target.address for target in links.targets}
        if _unsettled(resource, attribute, links):
            uncertain = resource.address
    for address in graph.all("aws_eip"):
        attached = any(
            address.get(name) or (address.is_unknown(name) and address.names(name))
            for name in ("instance", "network_interface")
        )
        if attached or address.address in used or address.get("allocation_id") in used:
            continue
        if uncertain:
            yield NotChecked("PF010", f"{address.address}: {uncertain} may use it, the plan does not say")
            continue
        hour = context.usd(address, "public_ipv4_idle.hour")
        price = f"costs {money(hour * HOURS)} a month" if hour is not None else "is billed every hour"
        yield Finding(
            "PF010",
            address.address,
            f"Nothing in this plan uses {address.address}. A public IPv4 address {price}, in use or not. Attach "
            f"it to something or delete the resource.",
            frozenset({"unused"}),
        )


RULES = (
    Rule(
        "PF001",
        "nat-without-gateway-endpoint",
        "S3 or DynamoDB traffic goes through a paid NAT gateway",
        "medium",
        nat_without_gateway_endpoint,
    ),
    Rule(
        "PF002",
        "nat-in-other-zone",
        "A subnet uses a NAT gateway in another zone",
        "medium",
        nat_in_other_zone,
    ),
    Rule("PF003", "overlapping-ranges", "Connected VPCs have overlapping ranges", "high", overlapping_ranges),
    Rule(
        "PF004",
        "private-subnet-is-public",
        "A private subnet has a route to the internet gateway",
        "high",
        private_subnet_is_public,
    ),
    Rule(
        "PF005",
        "port-open-to-everyone",
        "SSH, remote desktop or a database port is open to the internet",
        "high",
        port_open_to_everyone,
    ),
    Rule("PF006", "acl-allows-everything", "A network ACL filters nothing", "low", acl_allows_everything),
    Rule("PF007", "subnet-almost-full", "A subnet has almost no addresses left", "medium", subnet_almost_full),
    Rule("PF008", "missing-cost-tag", "Paid resources have no cost tag", "low", missing_cost_tag),
    Rule(
        "PF009",
        "connection-without-route",
        "A peering or a transit gateway attachment has no route",
        "medium",
        connection_without_route,
    ),
    Rule(
        "PF010",
        "idle-public-address",
        "A public IPv4 address is paid for and not used",
        "low",
        idle_public_address,
    ),
)
BY_ID = {rule.id: rule for rule in RULES}


@dataclass(frozen=True)
class Review:
    new: tuple[Finding, ...]
    existing: tuple[Finding, ...]
    fixed: tuple[Finding, ...]
    not_checked: tuple[NotChecked, ...]


def review(plan: Plan, table: PriceTable, usage: Usage, settings: Settings) -> Review:
    """Runs every rule on the network before and after the change."""
    old, _ = _run(plan.before, table, usage, settings)
    now, not_checked = _run(plan.after, table, usage, settings)
    parts_before: dict[tuple[str, str], set[str]] = {}
    for finding in old:
        parts_before.setdefault(_place(finding), set()).update(finding.parts)
    new: list[Finding] = []
    existing: list[Finding] = []
    for finding in now:
        added = finding.parts - parts_before.get(_place(finding), set())
        (new if added else existing).append(finding)
    still = {_place(f) for f in now}
    fixed = [f for f in old if _place(f) not in still]
    return Review(tuple(new), tuple(existing), tuple(fixed), not_checked)


def _run(
    graph: Graph, table: PriceTable, usage: Usage, settings: Settings
) -> tuple[list[Finding], tuple[NotChecked, ...]]:
    context = Context(graph, Network(graph), Calculator(graph, table, usage), settings)
    results = [result for rule in RULES for result in rule.check(context)]
    findings = [r for r in results if isinstance(r, Finding)]
    findings.sort(key=lambda f: (-SEVERITIES.index(BY_ID[f.rule].severity), f.rule, f.resource))
    return findings, tuple(dict.fromkeys(r for r in results if isinstance(r, NotChecked)))


def _place(finding: Finding) -> tuple[str, str]:
    # The tag rule reports all resources at once, so its first resource may change without a new problem.
    return finding.rule, "" if finding.rule == "PF008" else finding.resource


def money(amount: Decimal) -> str:
    rounded = amount.quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"-${-rounded:,}" if rounded < 0 else f"${rounded:,}"


def unit_price(amount: Decimal) -> str:
    """A unit price with all its digits: $0.052 and not $0.05."""
    text = f"{amount.normalize():f}"
    whole, _, digits = text.partition(".")
    return f"${whole}.{digits:0<2}"


def _join(names: list[str], limit: int = 5) -> str:
    shown = names[:limit]
    if len(names) > limit:
        shown.append(f"{len(names) - limit} more")
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"


def _names(tables: list[RouteTable]) -> str:
    return _join([table.name for table in tables])


def _unsettled(resource: Resource, attribute: str, links: Links) -> bool:
    """True when the configuration sets the attribute, but the plan does not say to what."""
    return links.incomplete and resource.is_unknown(attribute) and bool(resource.names(attribute))


def _says_private(name: str) -> bool:
    return re.search(r"(?<![a-z])private(?![a-z])", name.lower()) is not None
