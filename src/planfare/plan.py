"""Reads the output of `terraform show -json` and finds out which resource points at which.

An id is unknown until AWS has created the resource. For such an attribute the plan only says which names the
expression mentions, so the reader follows those names through variables, modules and count or for_each.
Where the plan does not settle the question, the answer is "not known" and never a guess that looks certain.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Json = dict[str, Any]
Key = int | str | None

ADDRESS = re.compile(r"^(?P<module>(?:module\.[^.\[]+(?:\[[^\]]+\])?\.)*)(?P<local>.+)$")
MODULE_STEP = re.compile(r"module\.([^.\[]+)(?:\[([^\]]+)\])?")
REFERENCE = re.compile(r"^(?P<type>[a-z][a-z0-9_]*)\.(?P<name>[\w-]+)(?:\[(?P<key>[^\]]+)\])?")
NOT_RESOURCES = {"var", "local", "module", "data", "each", "count", "path", "terraform", "self"}


class PlanError(Exception):
    """The file is not a plan we can read."""


@dataclass(frozen=True)
class Step:
    """One module call on the way to a resource."""

    name: str
    key: Key = None


@dataclass
class Resource:
    address: str
    type: str
    name: str
    key: Key
    module: tuple[Step, ...]
    values: Json
    unknown: Json
    config: Json = field(default_factory=dict)

    def get(self, name: str, default: Any = None) -> Any:
        value = self.values.get(name)
        return default if value is None else value

    def names(self, attribute: str) -> list[str]:
        """The names that the configuration of this attribute mentions."""
        return references(self.config.get("expressions", {}).get(attribute))

    def is_unknown(self, name: str) -> bool:
        """True when the value, or a part of it, is only known after apply."""
        return _contains_true(self.unknown.get(name))

    @property
    def display_name(self) -> str:
        tags = self.values.get("tags_all") or self.values.get("tags") or {}
        name = tags.get("Name") if isinstance(tags, dict) else None
        return name if isinstance(name, str) else ""

    def __hash__(self) -> int:
        return hash(self.address)


@dataclass(frozen=True)
class Links:
    """What an attribute points at."""

    targets: tuple[Resource, ...] = ()
    # True when the attribute may point at something that this plan does not name.
    incomplete: bool = False

    @property
    def one(self) -> Resource | None:
        """The target, if there is exactly one and nothing else is possible."""
        return self.targets[0] if len(self.targets) == 1 and not self.incomplete else None


@dataclass(frozen=True)
class Change:
    address: str
    actions: tuple[str, ...]
    before: Resource | None
    after: Resource | None

    @property
    def kind(self) -> str:
        if "create" in self.actions and "delete" in self.actions:
            return "replace"
        return {"no-op": "none", "read": "none"}.get(self.actions[0], self.actions[0])


class Graph:
    """All resources at one moment: before the change or after it."""

    def __init__(
        self,
        resources: Iterable[Resource],
        root_config: Json | None = None,
        region: str | None = None,
        default_tags: bool = False,
    ) -> None:
        self.resources = {resource.address: resource for resource in resources}
        self.root_config = root_config or {}
        self.region = region
        self.default_tags = default_tags  # a provider in this plan adds tags to every resource
        self._by_type: dict[str, list[Resource]] = {}
        self._by_id: dict[str, Resource] = {}
        self._by_config: dict[tuple[tuple[Step, ...], str, str], list[Resource]] = {}
        for resource in self.resources.values():
            self._by_type.setdefault(resource.type, []).append(resource)
            self._by_config.setdefault((resource.module, resource.type, resource.name), []).append(resource)
            for name in ("id", "arn", "allocation_id"):
                value = resource.values.get(name)
                # Some helper resources reuse the id of another resource, so the first real owner stays.
                if isinstance(value, str) and value and not resource.type.endswith("_association"):
                    self._by_id.setdefault(value, resource)

    def all(self, *types: str) -> list[Resource]:
        return [resource for name in types for resource in self._by_type.get(name, [])]

    def links(self, resource: Resource, attribute: str, *types: str) -> Links:
        """The resources of the given types that an attribute points at."""
        value = resource.values.get(attribute)
        known = [item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str) and item]
        targets: list[Resource] = []
        incomplete = False
        for item in known:
            target = self._by_id.get(item)
            if target is not None and target.type in types:
                targets.append(target)
            else:
                incomplete = True
        if resource.is_unknown(attribute):
            more = self.follow(resource, references(resource.config.get("expressions", {}).get(attribute)), types)
            targets += more.targets
            incomplete = incomplete or more.incomplete or not more.targets
        return Links(tuple(dict.fromkeys(targets)), incomplete)

    def follow(self, resource: Resource, names: list[str], types: tuple[str, ...]) -> Links:
        """The resources that a list of names from the configuration stands for."""
        return self._follow(resource.module, resource.key, resource.config, names, types, depth=0)

    def _follow(
        self,
        module: tuple[Step, ...],
        key: Key,
        config: Json,
        names: list[str],
        types: tuple[str, ...],
        depth: int,
    ) -> Links:
        if depth > 20:
            return Links((), True)
        by_position = any(name.startswith(("count.index", "each.")) for name in names)
        targets: list[Resource] = []
        incomplete = False
        for name in _longest_only(names):
            head = name.split(".", 1)[0]
            if head == "var" and module:
                found = self._variable(module, name.split(".")[1].split("[")[0], types, depth)
            elif head == "module":
                found = self._output(module, name, types, depth)
            elif head == "each" and name.startswith("each.value"):
                source = references(config.get("for_each_expression"))
                found = self._follow(module, key, {}, [*source, "each.key"], types, depth + 1) if source else Links()
            elif head in ("local", "data"):
                # The plan file does not say what a local value is made of.
                found = Links((), True)
            elif head in NOT_RESOURCES:
                continue
            else:
                match = REFERENCE.match(name)
                if match is None or match["type"] not in types:
                    continue
                instances = self._by_config.get((module, match["type"], match["name"]), [])
                found = Links(tuple(_choose(instances, _key(match["key"]), key if by_position else None)))
            picked = _literal_index(name) if head in ("var", "module") else None
            if picked is not None and len(found.targets) > 1:
                found = Links(tuple(_choose(list(found.targets), picked, None)), found.incomplete)
            elif by_position and head in ("var", "module") and len(found.targets) > 1:
                found = Links(tuple(_choose(list(found.targets), None, key)), found.incomplete)
            targets += found.targets
            incomplete = incomplete or found.incomplete
        # A local value next to a direct reference is usually a switch (local.create), not another target.
        return Links(tuple(dict.fromkeys(targets)), incomplete and not targets)

    def _variable(self, module: tuple[Step, ...], name: str, types: tuple[str, ...], depth: int) -> Links:
        parent = module[:-1]
        call = self._module_config(parent).get("module_calls", {}).get(module[-1].name, {})
        names = references(call.get("expressions", {}).get(name))
        return self._follow(parent, module[-1].key, call, names, types, depth + 1)

    def _output(self, module: tuple[Step, ...], name: str, types: tuple[str, ...], depth: int) -> Links:
        match = re.match(r"module\.([^.\[]+)(?:\[([^\]]+)\])?\.([\w-]+)", name)
        if match is None:
            return Links()
        config = self._module_config((*module, Step(match[1])))
        names = references(config.get("outputs", {}).get(match[3], {}).get("expression"))
        wanted = _key(match[2])
        steps = {r.module[len(module)] for r in self.resources.values() if _inside(r.module, module, match[1])}
        targets: list[Resource] = []
        incomplete = not steps
        for step in sorted(steps, key=lambda s: str(s.key)):
            if wanted is None or step.key == wanted:
                found = self._follow((*module, step), None, {}, names, types, depth + 1)
                targets += found.targets
                incomplete = incomplete or found.incomplete
        return Links(tuple(targets), incomplete)

    def _module_config(self, module: tuple[Step, ...]) -> Json:
        config = self.root_config
        for step in module:
            config = config.get("module_calls", {}).get(step.name, {}).get("module", {})
        return config


@dataclass
class Plan:
    before: Graph
    after: Graph
    changes: list[Change]
    terraform_version: str
    others: dict[str, int] = field(default_factory=dict)  # resources of other providers, counted by provider
    sensitive: frozenset[str] = frozenset()  # texts that Terraform marks as sensitive


def load(path: Path) -> Plan:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise PlanError(f"cannot read {path}: {error.strerror}") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PlanError(f"{path} is not JSON. Make it with: terraform show -json plan.tfplan > plan.json") from error
    return parse(raw)


def parse(raw: Any) -> Plan:
    if not isinstance(raw, dict) or "format_version" not in raw or "planned_values" not in raw:
        raise PlanError("this is not a Terraform plan. Make it with: terraform show -json plan.tfplan > plan.json")
    if str(raw["format_version"]).split(".")[0] != "1":
        raise PlanError(f"plan format {raw['format_version']} is not supported, only 1.x")
    if raw.get("errored"):
        raise PlanError("the plan stopped with an error, so it is not complete")
    root = raw.get("configuration", {}).get("root_module", {})
    region = _provider_region(raw)
    changes = []
    others: Counter[str] = Counter()
    sensitive: set[str] = set()
    for item in raw.get("resource_changes", []):
        if item.get("mode") != "managed":
            continue
        change = item["change"]
        for side in ("before", "after"):
            sensitive.update(_marked(change.get(side), change.get(f"{side}_sensitive")))
        if not item["type"].startswith("aws_"):
            others[item["type"].split("_")[0]] += 1
            continue
        before = after = None
        if change.get("before") is not None:
            before = _resource(item, change["before"], {}, {})
        if change.get("after") is not None:
            after = _resource(item, change["after"], change.get("after_unknown") or {}, root)
        changes.append(Change(item["address"], tuple(change["actions"]), before, after))
    return Plan(
        before=Graph((c.before for c in changes if c.before), None, region),
        after=Graph((c.after for c in changes if c.after), root, region, _has_default_tags(raw)),
        changes=changes,
        terraform_version=raw.get("terraform_version", ""),
        others=dict(others),
        sensitive=frozenset(sensitive),
    )


def _resource(item: Json, values: Json, unknown: Json, root: Json) -> Resource:
    match = ADDRESS.match(item["address"])
    module = tuple(Step(m[1], _key(m[2])) for m in MODULE_STEP.finditer(match["module"] if match else ""))
    config = root
    for step in module:
        config = config.get("module_calls", {}).get(step.name, {}).get("module", {})
    own: Json = next(
        (r for r in config.get("resources", []) if r["type"] == item["type"] and r["name"] == item["name"]),
        {},
    )
    return Resource(
        address=item["address"],
        type=item["type"],
        name=item["name"],
        key=item.get("index"),
        module=module,
        values=values,
        unknown=unknown if isinstance(unknown, dict) else {},
        config=own,
    )


def _provider_region(raw: Json) -> str | None:
    """The region of the default AWS provider. Newer provider versions also write it on every resource."""
    providers = raw.get("configuration", {}).get("provider_config", {})
    expression = providers.get("aws", {}).get("expressions", {}).get("region", {})
    region = expression.get("constant_value")
    if region is None:
        for name in expression.get("references", []):
            if name.startswith("var."):
                region = raw.get("variables", {}).get(name[4:], {}).get("value")
                break
    return region if isinstance(region, str) else None


def _has_default_tags(raw: Json) -> bool:
    providers = raw.get("configuration", {}).get("provider_config", {}).values()
    return any(p.get("name") == "aws" and "default_tags" in p.get("expressions", {}) for p in providers)


def references(expression: Any) -> list[str]:
    """Every name that an expression in the configuration mentions."""
    return list(_walk_references(expression))


def _walk_references(expression: Any) -> Iterator[str]:
    if isinstance(expression, dict):
        names = expression.get("references")
        if isinstance(names, list):
            yield from (name for name in names if isinstance(name, str))
        for name, value in expression.items():
            if name not in ("references", "constant_value"):
                yield from _walk_references(value)
    elif isinstance(expression, list):
        for value in expression:
            yield from _walk_references(value)


def _longest_only(references: list[str]) -> list[str]:
    """Terraform lists `a.b[0].id`, `a.b[0]` and `a.b` for one mention. Only the longest says everything."""
    unique = list(dict.fromkeys(references))
    return [name for name in unique if not any(o != name and o.startswith((f"{name}.", f"{name}[")) for o in unique)]


def _choose(instances: list[Resource], wanted: Key, position: Key) -> list[Resource]:
    """Picks the instance of a resource with count or for_each. Returns all of them when it cannot tell."""
    if wanted is not None:
        exact = [r for r in instances if r.key == wanted]
        if exact:
            return exact
        if isinstance(wanted, int) and wanted < len(instances):
            return [instances[wanted]]
        return []
    if len(instances) < 2 or position is None:
        return instances
    same = [r for r in instances if r.key == position]
    if same:
        return same
    if isinstance(position, int) and all(isinstance(r.key, int) for r in instances):
        return [instances[position % len(instances)]]  # what element() does
    return instances


def _key(text: str | None) -> Key:
    if text is None:
        return None
    if text.isdigit():
        return int(text)
    return text[1:-1] if text.startswith('"') and text.endswith('"') else None


def _literal_index(name: str) -> Key:
    match = re.search(r"\[([^\]]+)\]$", name)
    return _key(match[1]) if match else None


def _inside(path: tuple[Step, ...], parent: tuple[Step, ...], child: str) -> bool:
    return len(path) > len(parent) and path[: len(parent)] == parent and path[len(parent)].name == child


def _marked(value: Any, marks: Any) -> Iterator[str]:
    """The texts that the plan marks as sensitive. The plan file itself holds them readable."""
    if marks is True:
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            for item in value:
                yield from _marked(item, True)
        elif isinstance(value, str) and len(value) > 3:  # a shorter text would black out half of the report
            yield value
    elif isinstance(marks, dict) and isinstance(value, dict):
        for name, mark in marks.items():
            yield from _marked(value.get(name), mark)
    elif isinstance(marks, list) and isinstance(value, list):
        for item, mark in zip(value, marks, strict=False):
            yield from _marked(item, mark)


def _contains_true(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_contains_true(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_true(item) for item in value)
    return value is True
