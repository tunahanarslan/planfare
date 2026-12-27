from __future__ import annotations

import datetime as dt
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from planfare.cli import main

PLANS = Path(__file__).parent / "plans"
TODAY = dt.date(2027, 1, 15)
TOKEN = "test-token-that-must-not-be-printed"


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for name in ("GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT", "GITHUB_EVENT_PATH", "GITHUB_TOKEN", "GITHUB_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def run(name: str, *options: str) -> int:
    return main([str(PLANS / f"{name}.json"), *options], TODAY)


# Exit codes and files


def test_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("cost-create") == 0
    assert run("existing") == 1
    assert run("does-not-exist") == 2
    assert "cannot read" in capsys.readouterr().err


def test_a_file_that_is_not_a_plan(empty_folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for text in ("", "{}", "[]", '{"format_version": "2.0", "planned_values": {}}'):
        (empty_folder / "x.json").write_text(text, encoding="utf-8")
        assert main(["x.json"]) == 2
    assert "terraform show -json" in capsys.readouterr().err


def test_settings_are_found_by_their_name(empty_folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (empty_folder / "planfare.toml").write_text("[budget]\nmax_monthly_increase = 100", encoding="utf-8")
    assert run("cost-create") == 1
    assert "the limit is $100.00" in capsys.readouterr().out
    entry = '[[exception]]\nrule = "budget"\nmax_monthly_increase = 400\nreason = "New shop."\nexpires = 2027-01-15'
    (empty_folder / "planfare-exceptions.toml").write_text(entry, encoding="utf-8")
    assert run("cost-create") == 0
    assert "New shop." in capsys.readouterr().out


def test_a_mistake_in_the_settings_never_passes(empty_folder: Path) -> None:
    (empty_folder / "planfare.toml").write_text("[budget]\nmax = 100", encoding="utf-8")
    assert run("cost-change") == 2
    assert run("cost-change", "--config", "missing.toml") == 2


def test_files_are_written_also_when_the_check_fails(empty_folder: Path) -> None:
    assert run("existing", "--json", "a.json", "--markdown", "a.md", "--sarif", "a.sarif") == 1
    assert json.loads((empty_folder / "a.json").read_text(encoding="utf-8"))["passed"] is False
    assert "The check failed" in (empty_folder / "a.md").read_text(encoding="utf-8")
    assert json.loads((empty_folder / "a.sarif").read_text(encoding="utf-8"))["version"] == "2.1.0"
    assert run("existing", "--json", "no/such/folder.json") == 2


def test_title_cannot_leave_the_hidden_marker() -> None:
    with pytest.raises(SystemExit):
        run("existing", "--title", "a --> b")


# The comment, against a small copy of the GitHub API


class GitHub(HTTPServer):
    comments: list[dict[str, Any]]
    foreign: set[int]
    calls: list[tuple[str, str]]
    read_only = False
    broken = False


class Handler(BaseHTTPRequestHandler):
    server: GitHub

    def answer(self, code: int, data: Any) -> None:
        text = b"<html>" if self.server.broken else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def body(self) -> str:
        self.server.calls.append((self.command, self.path))
        assert self.headers["Authorization"] == f"Bearer {TOKEN}"
        return str(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}").get("body", ""))

    def do_GET(self) -> None:
        self.body()
        page = int(self.path.rsplit("page=", 1)[1])
        self.answer(200, self.server.comments[(page - 1) * 100 : page * 100])

    def do_POST(self) -> None:
        body = self.body()
        assert self.path == "/repos/me/shop/issues/7/comments"
        if self.server.read_only:
            self.answer(403, {"message": "Resource not accessible by integration"})
            return
        self.server.comments.append({"id": len(self.server.comments) + 1, "body": body})
        self.answer(201, {})

    def do_PATCH(self) -> None:
        body, number = self.body(), int(self.path.rsplit("/", 1)[1])
        if self.server.read_only or number in self.server.foreign:
            self.answer(403, {})
            return
        next(c for c in self.server.comments if c["id"] == number)["body"] = body
        self.answer(200, {})

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def github(empty_folder: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    server = GitHub(("127.0.0.1", 0), Handler)
    server.comments, server.foreign, server.calls = [], set(), []
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    (empty_folder / "event.json").write_text('{"pull_request": {"number": 7}}', encoding="utf-8")
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/shop")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(empty_folder / "event.json"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(empty_folder / "summary.md"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(empty_folder / "output"))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    yield server
    server.shutdown()
    server.server_close()


def test_one_comment_that_is_updated(github: GitHub) -> None:
    assert run("existing", "--github") == 1
    assert run("cost-create", "--github") == 0
    (comment,) = github.comments
    assert "rises by $398.10" in comment["body"]
    assert [method for method, _ in github.calls] == ["GET", "POST", "GET", "PATCH"]


def test_comment_is_found_behind_a_hundred_others(github: GitHub) -> None:
    github.comments = [{"id": i, "body": "hello"} for i in range(1, 131)]
    run("existing", "--github")
    run("existing", "--github")
    assert len(github.comments) == 131


def test_titles_keep_the_comments_of_two_plans_apart(github: GitHub) -> None:
    for title in ("network", "shop", "network"):
        run("existing", "--github", "--title", title)
    assert len(github.comments) == 2
    assert "### planfare (shop): the monthly cost" in github.comments[1]["body"]


def test_a_copied_marker_in_a_comment_of_somebody_else(github: GitHub) -> None:
    github.comments = [{"id": 1, "body": "<!-- planfare: -->\nmine"}]
    github.foreign = {1}
    run("existing", "--github")
    assert github.comments[0]["body"].endswith("mine")
    assert len(github.comments) == 2


def test_a_change_without_news_gets_no_comment_but_updates_an_old_one(github: GitHub) -> None:
    assert run("PF005-good", "--github") == 0
    quiet = list(github.comments)
    run("existing", "--github")
    run("PF005-good", "--github")
    assert quiet == []
    assert "does not change" in github.comments[0]["body"]


@pytest.mark.parametrize(("name", "code"), [("existing", 1), ("cost-create", 0)])
def test_read_only_token_of_a_fork(
    github: GitHub, empty_folder: Path, capsys: pytest.CaptureFixture[str], name: str, code: int
) -> None:
    github.read_only = True
    assert run(name, "--github") == code
    text = capsys.readouterr().out
    assert "::warning title=planfare could not write the comment::GitHub answered 403" in text
    assert "### planfare" in (empty_folder / "summary.md").read_text(encoding="utf-8")


def test_token_is_never_printed(github: GitHub, capsys: pytest.CaptureFixture[str]) -> None:
    run("existing", "--github")
    github.broken = True
    run("existing", "--github")
    captured = capsys.readouterr()
    assert "GitHub did not answer" in captured.out
    assert TOKEN not in captured.out + captured.err


def test_outputs_for_later_steps(github: GitHub, empty_folder: Path) -> None:
    run("existing", "--github", "--no-comment")
    text = (empty_folder / "output").read_text(encoding="utf-8")
    assert text.splitlines() == ["passed=false", "monthly-change=-3.65", "new-findings=2"]
    assert github.calls == []


def test_a_push_without_a_pull_request(github: GitHub, empty_folder: Path) -> None:
    (empty_folder / "event.json").write_text('{"ref": "refs/heads/main"}', encoding="utf-8")
    assert run("cost-create", "--github") == 0
    assert github.calls == []
