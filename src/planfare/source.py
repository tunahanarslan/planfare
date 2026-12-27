"""Finds the line of a resource in the Terraform files, so that a finding can be shown next to the code."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from planfare.plan import ADDRESS, MODULE_STEP

BLOCK = re.compile(r'^\s*(?:resource\s+"(?P<type>[^"]+)"|(?P<module>module))\s+"(?P<name>[^"]+)"')
LOCAL_SOURCE = re.compile(r'^\s*source\s*=\s*"(\.{1,2}/[^"]*)"')


@dataclass(frozen=True)
class Place:
    file: Path
    line: int


class Sources:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._folders: dict[Path, dict[str, tuple[Place, str]]] = {}

    def find(self, address: str) -> Place | None:
        """The line of the resource. For a module from a registry, the line that calls the module."""
        match = ADDRESS.match(address)
        if match is None:
            return self.fallback
        folder, call = self.root, None
        for step in MODULE_STEP.finditer(match["module"]):
            found = self._blocks(folder).get(f"module.{step[1]}")
            if found is None:
                return call or self.fallback
            call, source = found
            if not source:
                return call
            folder = (folder / source).resolve()
        found = self._blocks(folder).get(match["local"].split("[")[0])
        return found[0] if found else call or self.fallback

    @cached_property
    def fallback(self) -> Place | None:
        """Code scanning rejects a finding without a file, so the first file has to do."""
        files = sorted(self.root.glob("*.tf"), key=lambda f: (f.name != "main.tf", f.name))
        return Place(files[0], 1) if files else None

    def _blocks(self, folder: Path) -> dict[str, tuple[Place, str]]:
        if folder not in self._folders:
            blocks: dict[str, tuple[Place, str]] = {}
            for file in sorted(folder.glob("*.tf")):
                _read(file, blocks)
            self._folders[folder] = blocks
        return self._folders[folder]


def _read(file: Path, blocks: dict[str, tuple[Place, str]]) -> None:
    module = ""
    for number, line in enumerate(file.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if match := BLOCK.match(line):
            name = f"{match['type'] or 'module'}.{match['name']}"
            blocks.setdefault(name, (Place(file, number), ""))
            module = name if match["module"] else ""
        if module and (source := LOCAL_SOURCE.match(line)):
            blocks[module] = (blocks[module][0], source[1])
            module = ""
