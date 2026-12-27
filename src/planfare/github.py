"""Keeps one comment on the pull request up to date, so that ten pushes do not leave ten comments."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class CommentError(Exception):
    """GitHub did not accept the comment. The message never contains the token."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would send the token to another address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class PullRequest:
    def __init__(self, api: str, repository: str, number: int, token: str) -> None:
        self._base = f"{api}/repos/{repository}/issues"
        self._number = number
        self._token = token

    @classmethod
    def from_environment(cls, env: Mapping[str, str] = os.environ) -> PullRequest | None:
        """The pull request that this job runs for, or None when it runs for something else."""
        path = env.get("GITHUB_EVENT_PATH")
        if not path:
            return None
        event = json.loads(Path(path).read_text(encoding="utf-8"))
        number = (event.get("pull_request") or {}).get("number")
        if not isinstance(number, int):
            return None
        token = env.get("GITHUB_TOKEN", "")
        if not token:
            raise CommentError("there is no token")
        return cls(env.get("GITHUB_API_URL", "https://api.github.com"), env["GITHUB_REPOSITORY"], number, token)

    def comment(self, body: str, marker: str, create: bool = True) -> str:
        """Updates the comment that starts with the marker. Without one, writes a new comment."""
        text = f"{marker}\n{body}"
        for number in self._ours(marker):
            try:
                self._call("PATCH", f"/comments/{number}", {"body": text})
                return "updated"
            except urllib.error.HTTPError as error:
                if error.code not in (403, 404):  # somebody else wrote it, or it is gone
                    raise CommentError(_reason(error)) from error
        if not create:
            return "not needed"
        try:
            self._call("POST", f"/{self._number}/comments", {"body": text})
        except urllib.error.HTTPError as error:
            raise CommentError(_reason(error)) from error
        return "created"

    def _ours(self, marker: str) -> list[int]:
        found: list[int] = []
        page = 1
        while True:
            try:
                comments = self._call("GET", f"/{self._number}/comments?per_page=100&page={page}")
            except urllib.error.HTTPError as error:
                raise CommentError(_reason(error)) from error
            found += [c["id"] for c in comments if str(c.get("body", "")).startswith(marker)]
            if len(comments) < 100:
                return found
            page += 1

    def _call(self, method: str, path: str, data: dict[str, str] | None = None) -> Any:
        request = urllib.request.Request(
            self._base + path,
            method=method,
            data=None if data is None else json.dumps(data).encode(),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "planfare",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=20) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError:
            raise
        except (OSError, ValueError) as error:
            raise CommentError(f"GitHub did not answer: {type(error).__name__}") from error


def _reason(error: urllib.error.HTTPError) -> str:
    if error.code in (401, 403):
        return (
            f"GitHub answered {error.code}. The job needs the permission pull-requests: write. "
            "A pull request from a fork never gets it."
        )
    return f"GitHub answered {error.code}"
