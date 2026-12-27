"""The monthly cost of a resource, before and after the change.

The total holds only what the plan settles: hours, disk sizes, addresses. A price that depends on traffic is
shown next to it and is added only when the usage is written in the configuration. A resource without a price
in the table is listed as unknown. It never counts as free.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from planfare.plan import Graph, Plan, Resource
from planfare.prices import Price, PriceTable

HOURS = 730  # the number of hours AWS uses for a month
ZERO = Decimal(0)

# These have no hourly price and no price per GB of their own.
FREE = frozenset(
    """
    aws_vpc aws_subnet aws_vpc_ipv4_cidr_block_association aws_internet_gateway
    aws_internet_gateway_attachment aws_egress_only_internet_gateway aws_route aws_route_table
    aws_route_table_association aws_default_route_table aws_main_route_table_association
    aws_security_group aws_default_security_group aws_security_group_rule
    aws_vpc_security_group_ingress_rule aws_vpc_security_group_egress_rule aws_network_acl
    aws_network_acl_rule aws_network_acl_association aws_default_network_acl aws_vpc_peering_connection
    aws_vpc_peering_connection_accepter aws_vpc_peering_connection_options
    aws_vpc_endpoint_route_table_association aws_vpc_dhcp_options aws_vpc_dhcp_options_association
    aws_eip_association aws_network_interface aws_volume_attachment aws_lb_listener aws_lb_listener_rule
    aws_lb_target_group aws_lb_target_group_attachment aws_db_subnet_group aws_db_parameter_group
    aws_ec2_transit_gateway aws_ec2_transit_gateway_route aws_ec2_transit_gateway_route_table
    aws_ec2_transit_gateway_route_table_association aws_iam_role aws_iam_policy aws_iam_role_policy
    aws_iam_role_policy_attachment aws_iam_instance_profile aws_key_pair aws_launch_template
    """.split()
)


@dataclass(frozen=True)
class Item:
    """One line of the monthly sum."""

    label: str
    quantity: Decimal
    price: Price
    # The price list counts gp3 throughput in GiBps, Terraform in MiBps.
    divide: int = 1

    @property
    def monthly(self) -> Decimal:
        return self.quantity * self.price.usd / self.divide


@dataclass(frozen=True)
class Traffic:
    """A price that depends on use."""

    price: Price
    unit: str
    amount: Decimal | None

    @property
    def monthly(self) -> Decimal:
        return self.price.usd * (self.amount or ZERO)


@dataclass
class Cost:
    items: list[Item] = field(default_factory=list)
    traffic: list[Traffic] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unknown: str = ""
    free: bool = False

    @property
    def monthly(self) -> Decimal:
        return sum((x.monthly for x in self.items), ZERO) + sum((x.monthly for x in self.traffic), ZERO)


@dataclass(frozen=True)
class CostChange:
    address: str
    kind: str
    before: Cost | None
    after: Cost | None

    @property
    def old(self) -> Decimal:
        return self.before.monthly if self.before else ZERO

    @property
    def new(self) -> Decimal:
        return self.after.monthly if self.after else ZERO

    @property
    def delta(self) -> Decimal:
        return self.new - self.old

    @property
    def unknown(self) -> str:
        sides = [side.unknown for side in (self.after, self.before) if side and side.unknown]
        return sides[0] if sides else ""


Usage = Callable[[str], Decimal | None]


class NoPrice(Exception):
    """The table has no price for this resource."""


class Calculator:
    def __init__(self, graph: Graph, table: PriceTable, usage: Usage) -> None:
        self.graph = graph
        self.table = table
        self.usage = usage
        self._with_eip = self._instances_with_eip()

    def cost(self, resource: Resource) -> Cost:
        if resource.type in FREE:
            return Cost(free=True)
        method = getattr(self, f"_{resource.type}", None)
        if method is None:
            return Cost(unknown=f"{resource.type} is not in the price table")
        cost = Cost()
        try:
            method(resource, cost)
        except NoPrice as reason:
            return Cost(unknown=str(reason))
        return cost

    def price(self, resource: Resource, key: str) -> Price:
        region = self.region(resource)
        if region is None:
            raise NoPrice("the region is not in the plan")
        if region not in self.table.regions:
            raise NoPrice(f"the price table has no prices for {region}")
        price = self.table.find(region, key)
        if price is None:
            raise NoPrice(f"the price table has no row for {key}")
        return price

    def region(self, resource: Resource) -> str | None:
        region = resource.get("region") or self.graph.region
        zone = resource.get("availability_zone")
        return region or (zone[:-1] if isinstance(zone, str) else None)

    def _hours(self, resource: Resource, cost: Cost, key: str, label: str, count: int = 1) -> None:
        if count:
            cost.items.append(Item(label, Decimal(HOURS * count), self.price(resource, key)))

    def _traffic(self, resource: Resource, cost: Cost, key: str, unit: str) -> None:
        cost.traffic.append(Traffic(self.price(resource, key), unit, self.usage(resource.address)))

    def _addresses(self, resource: Resource, cost: Cost, count: int) -> None:
        plural = "address" if count == 1 else "addresses"
        self._hours(resource, cost, "public_ipv4.hour", f"{count} public IPv4 {plural}", count)

    def _aws_nat_gateway(self, resource: Resource, cost: Cost) -> None:
        if resource.get("availability_mode") == "regional":
            raise NoPrice(
                "a regional NAT gateway is billed per zone, and the plan does not say how many zones"
            )
        self._hours(resource, cost, "nat_gateway.hour", "NAT gateway hours")
        self._traffic(resource, cost, "nat_gateway.gb", "GB")

    def _aws_eip(self, resource: Resource, cost: Cost) -> None:
        pools = (resource.get("customer_owned_ipv4_pool", ""), resource.get("public_ipv4_pool", ""))
        if any(pool.startswith("ipv4pool-") for pool in pools):
            raise NoPrice("the address comes from your own pool")
        self._addresses(resource, cost, 1)

    def _aws_lb(self, resource: Resource, cost: Cost) -> None:
        kind = resource.get("load_balancer_type", "application")
        if kind not in ("application", "network"):
            raise NoPrice(f"a load balancer of type {kind} is not in the price table")
        self._hours(resource, cost, f"lb.{kind}.hour", f"{kind} load balancer hours")
        if self._faces_internet(resource, cost):
            mapped = resource.get("subnet_mapping", [])
            # An Elastic IP given to the load balancer is a resource of its own and is counted there.
            own = sum(1 for m in mapped if m.get("allocation_id"))
            subnets = self.subnet_count(resource, "subnets") or len(mapped)
            if subnets:
                self._addresses(resource, cost, max(subnets - own, 0))
            else:
                cost.notes.append("the number of public addresses is not in the plan")
        self._traffic(resource, cost, f"lb.{kind}.lcu_hour", "capacity unit hour")

    def _faces_internet(self, resource: Resource, cost: Cost) -> bool:
        if resource.is_unknown("internal") and "internal" in resource.config.get("expressions", {}):
            cost.notes.append("the plan does not say if the load balancer is public")
            return False
        # Without the argument a load balancer is public.
        return resource.get("internal") is not True

    def _aws_elb(self, resource: Resource, cost: Cost) -> None:
        self._hours(resource, cost, "lb.classic.hour", "classic load balancer hours")
        if self._faces_internet(resource, cost):
            subnets = self.subnet_count(resource, "subnets")
            if subnets:
                self._addresses(resource, cost, subnets)
            else:
                cost.notes.append("the number of public addresses is not in the plan")
        self._traffic(resource, cost, "lb.classic.gb", "GB")

    def _aws_vpc_endpoint(self, resource: Resource, cost: Cost) -> None:
        kind = resource.get("vpc_endpoint_type", "Gateway")
        if kind == "Gateway":
            cost.free = True
            return
        if kind != "Interface":
            raise NoPrice(f"a VPC endpoint of type {kind} is not in the price table")
        zones = self.subnet_count(resource, "subnet_ids")
        if not zones:
            raise NoPrice(
                "an interface endpoint is billed per zone, and the plan does not say how many zones"
            )
        label = "1 endpoint zone" if zones == 1 else f"{zones} endpoint zones"
        self._hours(resource, cost, "vpc_endpoint_interface.hour", label, zones)
        self._traffic(resource, cost, "vpc_endpoint_interface.gb", "GB")

    def _aws_ec2_transit_gateway_vpc_attachment(self, resource: Resource, cost: Cost) -> None:
        self._hours(resource, cost, "transit_gateway_attachment.hour", "transit gateway attachment hours")
        self._traffic(resource, cost, "transit_gateway_attachment.gb", "GB")

    def _aws_instance(self, resource: Resource, cost: Cost) -> None:
        kind = resource.get("instance_type")
        if not kind:
            raise NoPrice("the instance type is not in the plan")
        if resource.get("tenancy", "default") != "default":
            raise NoPrice("only shared tenancy is in the price table")
        if resource.get("instance_market_options"):
            raise NoPrice("spot prices change all the time and are not in the price table")
        self._hours(resource, cost, f"ec2.linux.{kind}.hour", f"{kind} hours, Linux")
        disks = resource.get("root_block_device", [])
        root = disks[0] if disks else {}
        if root.get("volume_size") and root.get("volume_type"):
            self._disk(resource, cost, root, root["volume_type"])
        else:
            cost.notes.append("the size of the root disk is not in the plan")
        for disk in resource.get("ebs_block_device", []):
            if disk.get("volume_size"):
                self._disk(resource, cost, disk, disk.get("volume_type") or "gp2")
            else:
                cost.notes.append("the size of a disk is not in the plan")
        if resource.address not in self._with_eip and self._gets_public_address(resource):
            self._addresses(resource, cost, 1)

    def _aws_ebs_volume(self, resource: Resource, cost: Cost) -> None:
        if not resource.get("size"):
            raise NoPrice("the disk size is not in the plan")
        # The provider documentation names gp2 as the default type.
        disk = {
            "volume_size": resource.get("size"),
            "iops": resource.get("iops"),
            "throughput": resource.get("throughput"),
        }
        self._disk(resource, cost, disk, resource.get("type", "gp2"))

    def _disk(self, resource: Resource, cost: Cost, disk: dict[str, int | None], kind: str) -> None:
        size = Decimal(disk["volume_size"] or 0)
        cost.items.append(Item(f"{size} GB {kind} disk", size, self.price(resource, f"ebs.{kind}.gb_month")))
        if kind == "gp3":
            # 3,000 IOPS and 125 MiB/s are included.
            iops = Decimal(max((disk.get("iops") or 0) - 3000, 0))
            speed = Decimal(max((disk.get("throughput") or 0) - 125, 0))
            if iops:
                cost.items.append(
                    Item(f"{iops} extra IOPS", iops, self.price(resource, "ebs.gp3.iops_month"))
                )
            if speed:
                price = self.price(resource, "ebs.gp3.gibps_month")
                cost.items.append(Item(f"{speed} MiB/s extra throughput", speed, price, divide=1024))

    def _aws_db_instance(self, resource: Resource, cost: Cost) -> None:
        engine, kind = resource.get("engine"), resource.get("instance_class")
        if not engine or not kind:
            raise NoPrice("the database engine or size is not in the plan")
        if engine not in ("postgres", "mysql"):
            raise NoPrice(f"the database engine {engine} is not in the price table")
        zones = "multi_az" if resource.get("multi_az") is True else "single_az"
        label = f"{kind} hours, {engine}, {'two zones' if zones == 'multi_az' else 'one zone'}"
        self._hours(resource, cost, f"rds.{engine}.{zones}.{kind}.hour", label)
        storage = resource.get("storage_type") or ("io1" if resource.get("iops") else "gp2")
        size = resource.get("allocated_storage")
        if size:
            price = self.price(resource, f"rds.{engine}.{zones}.{storage}.gb_month")
            cost.items.append(Item(f"{size} GB {storage} storage", Decimal(size), price))
            if storage == "gp3" and resource.get("iops"):
                cost.notes.append("extra IOPS are not counted")
        else:
            cost.notes.append("the storage size is not in the plan")
        if resource.get("publicly_accessible") is True:
            self._addresses(resource, cost, 1)

    def subnet_count(self, resource: Resource, attribute: str) -> int:
        """How many subnets a list has. 0 means that the plan does not say."""
        value = resource.values.get(attribute)
        unknown = resource.unknown.get(attribute)
        # A list with a fixed length but unknown items looks like [null, null] or [true, true].
        for candidate in (unknown, value):
            if isinstance(candidate, list) and candidate:
                return max(len(candidate), len(value) if isinstance(value, list) else 0)
        links = self.graph.links(resource, attribute, "aws_subnet")
        return 0 if links.incomplete else len(links.targets)

    def _gets_public_address(self, resource: Resource) -> bool:
        wish = resource.values.get("associate_public_ip_address")
        if wish is not None:
            return bool(wish)
        subnet = self.graph.links(resource, "subnet_id", "aws_subnet").one
        return subnet is not None and subnet.get("map_public_ip_on_launch") is True

    def _instances_with_eip(self) -> set[str]:
        """An Elastic IP replaces the public address of the instance, so it must not be counted twice."""
        found = set()
        for resource, attribute in [
            *((r, "instance") for r in self.graph.all("aws_eip")),
            *((r, "instance_id") for r in self.graph.all("aws_eip_association")),
        ]:
            found |= {t.address for t in self.graph.links(resource, attribute, "aws_instance").targets}
        return found


def compare(plan: Plan, table: PriceTable, usage: Usage) -> list[CostChange]:
    """The cost of every AWS resource in the plan, with the largest change first."""
    old, new = Calculator(plan.before, table, usage), Calculator(plan.after, table, usage)
    changes = [
        CostChange(
            address=change.address,
            kind=change.kind,
            before=old.cost(change.before) if change.before else None,
            after=new.cost(change.after) if change.after else None,
        )
        for change in plan.changes
    ]
    return sorted(changes, key=lambda c: (-abs(c.delta), c.address))
