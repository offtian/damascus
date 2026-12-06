"""The PR writer, with the GitHub API and git replaced by recorders."""

import base64
import json
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from damascus import pr
from damascus.contracts import BoxResult, BoxStatus, TestReport, Ticket

TICKET = Ticket(
    ticket_id=uuid4(),
    spec_revision=1,
    repo="offtian/damascus",
    base_commit="a" * 40,
    spec="add a thing\nwith detail",
    acceptance_tests=("tests/test_thing.py::test_thing",),
    file_scope=("src/**",),
)
RESULT = BoxResult(
    ticket_id=TICKET.ticket_id,
    spec_revision=1,
    status=BoxStatus.COMPLETED,
    patch="P",
    test_patch="T",
    tests=TestReport(passed=3, failed=0, errors=0),
    turns_used=4,
    tokens_used=500,
)
TOKEN = "ghs_secret"


class Recorder:
    def __init__(self, *, existing: list[dict[str, str]] | None = None, pushed: str = "") -> None:
        self.api: list[tuple[str, str, str, dict[str, Any] | None]] = []
        self.git: list[tuple[str, ...]] = []
        self.existing, self.pushed = existing or [], pushed

    def call(self, method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        self.api.append((method, path, token, body))
        if path.startswith("/app/installations/"):
            return {"token": TOKEN}
        if path.endswith("/installation"):
            return {"id": 7}
        if "/pulls?" in path:
            return self.existing
        if method == "POST":
            return {"html_url": "https://github.com/offtian/damascus/pull/9"}
        return {"default_branch": "main"}

    def run_git(self, *args: str, cwd: Path, token: str) -> str:
        assert token == TOKEN and cwd.is_dir()
        self.git.append(args)
        return self.pushed if args[0] == "ls-remote" else ""


def open_with(rec: Recorder, branch: str = "ticket-x-r1") -> str:
    return pr.open_pull_request(TICKET, RESULT, branch, TOKEN, call=rec.call, run_git=rec.run_git)


def decode(part: str) -> Any:
    return json.loads(base64.urlsafe_b64decode(part + "=="))


def test_the_installation_token_asks_for_one_repository_and_two_permissions(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True
    )
    rec = Recorder()
    assert pr.installation_token("offtian/damascus", "123", key, rec.call) == TOKEN
    (_, _, jwt, _), (method, path, _, body) = rec.api
    assert (method, path) == ("POST", "/app/installations/7/access_tokens")
    assert body == {
        "repositories": ["damascus"],
        "permissions": {"contents": "write", "pull_requests": "write"},
    }
    header, claims, _signature = jwt.split(".")
    assert decode(header) == {"alg": "RS256", "typ": "JWT"}
    assert decode(claims)["iss"] == "123"


def test_the_patch_is_pushed_on_the_workflow_branch_and_one_pr_is_opened() -> None:
    rec = Recorder()
    assert open_with(rec).endswith("/pull/9")
    verbs = [args[4] if args[0] == "-c" else args[0] for args in rec.git]
    assert verbs == ["ls-remote", "clone", "checkout", "apply", "apply", "commit", "push"]
    assert ("checkout", "--quiet", "-b", "ticket-x-r1", "a" * 40) in rec.git
    assert rec.git[-1][-1] == "HEAD:refs/heads/ticket-x-r1"
    method, path, _, body = rec.api[-1]
    assert (method, path) == ("POST", "/repos/offtian/damascus/pulls")
    assert body is not None
    assert (body["head"], body["base"], body["title"]) == ("ticket-x-r1", "main", "add a thing")
    assert body["draft"] is False
    for line in ("add a thing", "tests/test_thing.py::test_thing", "3 passed", "4 turns"):
        assert line in body["body"]


def test_no_token_reaches_a_command_line() -> None:
    rec = Recorder()
    open_with(rec)
    assert not any(TOKEN in arg for args in rec.git for arg in args)


def test_a_pr_that_is_already_open_is_returned_without_pushing() -> None:
    rec = Recorder(existing=[{"html_url": "https://github.com/offtian/damascus/pull/4"}])
    assert open_with(rec).endswith("/pull/4")
    assert rec.git == []
    assert all(method == "GET" for method, *_ in rec.api)


def test_a_branch_pushed_before_a_failure_is_reused() -> None:
    rec = Recorder(pushed="abc\trefs/heads/b")
    open_with(rec)
    assert [args[0] for args in rec.git] == ["ls-remote"]
    assert rec.api[-1][0] == "POST"


def test_git_failures_do_not_echo_the_token(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="clone failed") as err:
        pr.git("clone", "--quiet", f"file:///{TOKEN}", ".", cwd=tmp_path, token=TOKEN)
    assert TOKEN not in str(err.value)


def test_a_reading_token_can_ask_for_read_only_permissions(tmp_path: Path) -> None:
    key = tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True
    )
    rec = Recorder()
    pr.installation_token("offtian/damascus", "123", key, rec.call, {"contents": "read"})
    assert rec.api[-1][3] == {"repositories": ["damascus"], "permissions": {"contents": "read"}}


def test_the_head_commit_is_the_tip_of_the_default_branch() -> None:
    sha = "d" * 40
    paths: list[str] = []

    def call(method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        paths.append(path)
        return {"default_branch": "trunk"} if path == "/repos/o/r" else {"sha": sha}

    assert pr.head_commit("o/r", TOKEN, call) == sha
    assert paths == ["/repos/o/r", "/repos/o/r/commits/trunk"]


def test_a_head_that_is_not_a_commit_hash_is_refused() -> None:
    def call(method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        return {"default_branch": "main", "sha": "not-a-hash"}

    with pytest.raises(RuntimeError, match="head of o/r"):
        pr.head_commit("o/r", TOKEN, call)
