"""Open the pull request for a passing patch, as the GitHub App.

The orchestrator is the only GitHub writer. It signs a short-lived App JWT, trades it for an
installation token limited to the one repository and to the two permissions a PR needs, pushes a
branch with the patch applied to the ticket's base commit, and opens the PR. The token is passed
to git through the environment, never on a command line or in a URL. The App is never granted
the `workflows` permission, so a branch cannot change the CI that checks it, and no merge right
is requested.

Standard library plus the `git` and `openssl` binaries, so there is no dependency to vet.
"""

import base64
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from damascus.contracts import BoxResult, Ticket

API = "https://api.github.com"
GIT_HOST = "https://github.com"
PERMISSIONS = {"contents": "write", "pull_requests": "write"}  # what the installation token gets
BOT_NAME = "damascus[bot]"
BOT_EMAIL = "damascus@users.noreply.github.com"

type Api = Callable[[str, str, str, dict[str, Any] | None], Any]
type Git = Callable[..., str]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: str, key_path: Path, now: float | None = None) -> str:
    """A 9-minute RS256 token that proves we hold the App's private key."""
    issued = int(now if now is not None else time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(json.dumps({"iat": issued - 60, "exp": issued + 540, "iss": app_id}).encode())
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=f"{header}.{claims}".encode(),
        capture_output=True,
        check=True,
    ).stdout
    return f"{header}.{claims}.{_b64(signature)}"


def api(method: str, path: str, token: str, body: dict[str, Any] | None = None) -> Any:
    request = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def git(*args: str, cwd: Path, token: str) -> str:
    """Run git with the token supplied as a request header through the environment."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        # git echoes remote URLs and never the header, but scrub in case a server does
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.replace(token, '***')[-500:]}")
    return done.stdout


def installation_token(
    repo: str,
    app_id: str,
    key_path: Path,
    call: Api = lambda m, p, t, b: api(m, p, t, b),
    permissions: Mapping[str, str] = PERMISSIONS,
) -> str:
    """An installation token for `repo` alone, with only `permissions` (PERMISSIONS by default;
    a caller that only reads asks for read)."""
    jwt = app_jwt(app_id, key_path)
    installation = call("GET", f"/repos/{repo}/installation", jwt, None)["id"]
    name = repo.split("/")[1]
    grant = call(
        "POST",
        f"/app/installations/{installation}/access_tokens",
        jwt,
        {"repositories": [name], "permissions": permissions},
    )
    return grant["token"]


def head_commit(repo: str, token: str, call: Api = lambda m, p, t, b: api(m, p, t, b)) -> str:
    """The commit at the tip of the repository's default branch, as a 40-character hash."""
    branch = call("GET", f"/repos/{repo}", token, None)["default_branch"]
    sha = str(call("GET", f"/repos/{repo}/commits/{branch}", token, None)["sha"])
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError(f"GitHub gave {sha!r} for the head of {repo}")
    return sha


def describe(ticket: Ticket, result: BoxResult) -> str:
    """The PR description: the spec, what was checked and what it cost; nothing the agent wrote."""
    tests = result.tests
    return "\n".join(
        [
            "## Spec",
            ticket.spec,
            "",
            "## Acceptance tests",
            *(f"- `{test}`" for test in ticket.acceptance_tests),
            "",
            "## Checks",
            f"- Tests in the dev box: {tests.passed} passed, {tests.failed} failed, "
            f"{tests.errors} errors",
            "- The reviewer approved the patch, and the repository's tests passed on it in a "
            "fresh box with no network.",
            "",
            "## Cost",
            f"{result.turns_used} turns, {result.tokens_used} tokens.",
            "",
            f"Ticket `{ticket.ticket_id}`, spec revision {ticket.spec_revision}, "
            f"base `{ticket.base_commit[:12]}`.",
        ]
    )


def open_pull_request(
    ticket: Ticket,
    result: BoxResult,
    branch: str,
    token: str,
    *,
    call: Api = lambda m, p, t, b: api(m, p, t, b),
    run_git: Git = git,
) -> str:
    """Push the patch on `branch` and open a PR; a PR already open for the branch is returned.

    Safe to run again after a failure part-way: the branch is keyed on the workflow, the push is
    skipped when the remote branch exists, and an existing PR for it is reused.
    """
    owner = ticket.repo.split("/")[0]
    existing = call(
        "GET", f"/repos/{ticket.repo}/pulls?head={owner}:{branch}&state=all", token, None
    )
    if existing:
        return existing[0]["html_url"]
    default = call("GET", f"/repos/{ticket.repo}", token, None)["default_branch"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        url = f"{GIT_HOST}/{ticket.repo}.git"
        pushed = run_git("ls-remote", "--heads", url, branch, cwd=work, token=token).strip()
        if not pushed:  # a retry after the push but before the PR reuses the branch
            run_git("clone", "--quiet", url, ".", cwd=work, token=token)
            run_git("checkout", "--quiet", "-b", branch, ticket.base_commit, cwd=work, token=token)
            for patch in (result.patch, result.test_patch):
                if patch:
                    (work / ".damascus.patch").write_text(patch)
                    run_git("apply", "--index", ".damascus.patch", cwd=work, token=token)
                    (work / ".damascus.patch").unlink()
            run_git(
                "-c",
                f"user.name={BOT_NAME}",
                "-c",
                f"user.email={BOT_EMAIL}",
                "commit",
                "--quiet",
                "-m",
                ticket.spec.splitlines()[0][:72],
                cwd=work,
                token=token,
            )
            run_git(
                "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}", cwd=work, token=token
            )
    made = call(
        "POST",
        f"/repos/{ticket.repo}/pulls",
        token,
        {
            "title": ticket.spec.splitlines()[0][:72],
            "head": branch,
            "base": default,
            "body": describe(ticket, result),
            "draft": False,
        },
    )
    return made["html_url"]
