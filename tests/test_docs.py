"""The documentation quotes real output. These tests fail when the two drift apart."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from conftest import example

from planfare.config import load_config, load_waivers
from planfare.prices import load_table
from planfare.rules import BY_ID, Settings, review

ROOT = Path(__file__).parents[1]
RULES = (ROOT / "docs" / "rules.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("rule", BY_ID)
def test_rule_page_quotes_the_real_text(rule: str) -> None:
    section = RULES.split(f"\n## {rule}\n")[1].split("\n## ")[0]
    quote = " ".join(line[2:] for line in section.splitlines() if line.startswith("> "))
    texts = [f.text for f in review(example(f"{rule}-bad"), load_table(), lambda _: None, Settings()).new]
    assert quote in texts
    assert section.strip().startswith(BY_ID[rule].title)
    assert f"| [{rule}](#{rule.lower()}) | {BY_ID[rule].severity} |" in RULES


def test_readme_settings_are_valid(tmp_path: Path) -> None:
    blocks = re.findall(r"```toml\n(.*?)```", README, re.DOTALL)
    settings, exceptions = blocks
    for name, text in (("a.toml", settings), ("b.toml", exceptions)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert load_config(tmp_path / "a.toml").max_monthly_increase == 50
    assert len(load_waivers(tmp_path / "b.toml")) == 2


def test_readme_numbers() -> None:
    table = load_table()
    keys = {row.key for row in table.rows}
    assert f"{len(table.rows)} prices" in README
    assert f"({len(keys)} for each of {len(table.regions)} regions)" in README
    assert f"read on {table.checked}" in README
    for rule in BY_ID.values():
        assert f"| {rule.id} | {rule.severity} |" in README
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert f"tunahanarslan/planfare@v{version}" in README


def test_no_dashes_in_texts() -> None:
    for file in (*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("site/*.html")):
        text = file.read_text(encoding="utf-8")
        assert not re.search("[\u2013\u2014]", text), file.name


def test_release_workflow_uses_this_version() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert f"uses: tunahanarslan/planfare@v{version}\n" in workflow
    for page in ("index.html", "tr.html"):
        assert f"tunahanarslan/planfare@v{version}\n" in (ROOT / "site" / page).read_text(encoding="utf-8")


@pytest.mark.parametrize("page", ["index.html", "tr.html"])
def test_site_numbers(page: str) -> None:
    text = (ROOT / "site" / page).read_text(encoding="utf-8")
    table = load_table()
    assert f"<li>{len(table.rows)} " in text
    assert str(table.checked) in text
    assert all(region in text for region in table.regions)
    assert re.findall(r'<th scope="row">(PF\d+)</th>', text) == list(BY_ID)
