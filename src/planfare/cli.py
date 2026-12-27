"""The command line. Exit code 0: passed, 1: the gate failed, 2: the input or the settings are wrong."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from planfare import report
from planfare.config import Config, ConfigError, load_config, load_waivers
from planfare.gate import Result, judge
from planfare.github import CommentError, PullRequest
from planfare.plan import PlanError, load
from planfare.prices import load_table
from planfare.source import Sources

CONFIG = Path("planfare.toml")
EXCEPTIONS = Path("planfare-exceptions.toml")


def main(arguments: Sequence[str] | None = None, today: dt.date | None = None) -> int:
    options = _parser().parse_args(arguments)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        config = load_config(options.config or CONFIG) if options.config or CONFIG.exists() else Config()
        exceptions = options.exceptions or EXCEPTIONS
        waivers = load_waivers(exceptions) if options.exceptions or EXCEPTIONS.exists() else ()
        plan = load(options.plan)
        day = today or dt.datetime.now(dt.UTC).date()
        result = judge(plan, load_table(), config, waivers, day)
        print(report.terminal(result), end="")
        if options.markdown:
            _write(options.markdown, report.markdown(result))
        if options.json:
            _write(options.json, json.dumps(report.as_json(result), indent=2) + "\n")
        if options.sarif:
            base = Path(os.environ.get("GITHUB_WORKSPACE") or ".")
            data = report.sarif(result, Sources(options.source), base)
            _write(options.sarif, json.dumps(data, indent=2) + "\n")
    except (PlanError, ConfigError) as error:
        print(f"planfare: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"planfare: cannot write {error.filename}: {error.strerror}", file=sys.stderr)
        return 2
    if options.github:
        _github(result, options.title, options.comment)
    return 1 if result.failures else 0


def _github(result: Result, title: str, comment: bool) -> None:
    """Job summary, outputs and the comment. A comment that fails is a warning: the result still counts."""
    text = report.markdown(result)
    if title:
        text = text.replace("### planfare:", f"### planfare ({title}):", 1)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as file:
            file.write(text)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"passed={'false' if result.failures else 'true'}\n")
            file.write(f"monthly-change={result.delta:.2f}\n")
            file.write(f"new-findings={len(result.review.new)}\n")
    if not comment:
        return
    worth_a_comment = bool(result.changed or result.unknown or result.failures or result.review.new)
    try:
        pull_request = PullRequest.from_environment()
        if pull_request is None:
            print("This job does not run for a pull request, so there is no comment.")
            return
        done = pull_request.comment(text, f"<!-- planfare:{title} -->", create=worth_a_comment)
        print(f"Comment on the pull request: {done}.")
    except CommentError as error:
        print(f"::warning title=planfare could not write the comment::{error} The report is in the job summary.")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _title(text: str) -> str:
    if not re.fullmatch(r"[\w ./]{0,60}", text):
        raise argparse.ArgumentTypeError("use letters, digits, spaces, dots and slashes, 60 characters at most")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="planfare",
        description="Shows the monthly AWS cost change and the network mistakes in a Terraform plan.",
        epilog="Exit code 0: passed, 1: the gate failed, 2: the input or the settings are wrong.",
    )
    parser.add_argument("plan", type=Path, help="the plan as JSON: terraform show -json plan.tfplan > plan.json")
    parser.add_argument("--config", type=Path, metavar="FILE", help=f"settings, default {CONFIG} if it exists")
    parser.add_argument("--exceptions", type=Path, metavar="FILE", help=f"default {EXCEPTIONS} if it exists")
    parser.add_argument("--markdown", type=Path, metavar="FILE", help="also write the report as Markdown")
    parser.add_argument("--json", type=Path, metavar="FILE", help="also write the result as JSON")
    parser.add_argument("--sarif", type=Path, metavar="FILE", help="also write the findings for code scanning")
    parser.add_argument("--source", type=Path, default=Path("."), metavar="DIR", help="the Terraform files, for SARIF")
    parser.add_argument("--github", action="store_true", help="write the job summary, the outputs and the comment")
    parser.add_argument("--no-comment", dest="comment", action="store_false", help="no comment with --github")
    parser.add_argument("--title", type=_title, default="", help="keeps the comments of several plans apart")
    parser.add_argument("--version", action="version", version=f"planfare {_version()}")
    return parser


def _version() -> str:
    try:
        return version("planfare")
    except PackageNotFoundError:
        return "from source"
