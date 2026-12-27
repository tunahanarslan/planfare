"""The price table. Every row carries the AWS file it was read from and the day it was read."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from importlib import resources


@dataclass(frozen=True)
class Price:
    region: str
    key: str
    usd: Decimal
    unit: str
    description: str
    sku: str
    effective: str
    source: str
    checked: str


class PriceTable:
    def __init__(self, rows: list[Price]) -> None:
        self.rows = rows
        self._index = {(row.region, row.key): row for row in rows}
        if len(self._index) != len(rows):
            raise ValueError("the price table has the same key twice")

    @property
    def regions(self) -> list[str]:
        return sorted({row.region for row in self.rows})

    @property
    def checked(self) -> str:
        """The day of the oldest row."""
        return min(row.checked for row in self.rows)

    def find(self, region: str, key: str) -> Price | None:
        return self._index.get((region, key))


@cache
def load_table() -> PriceTable:
    text = resources.files("planfare").joinpath("data/prices.csv").read_text(encoding="utf-8")
    rows = []
    for row in csv.DictReader(text.splitlines()):
        usd = Decimal(row.pop("usd"))
        rows.append(Price(usd=usd, **row))
    return PriceTable(rows)
