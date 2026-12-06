"""A box tries to reach the internet, the Mac, other containers, GitHub and any credential.

Each probe runs inside a box started from a repository image, as the dev worker would run, and
every attempt must fail. The relay is the one control that must work, so a probe that fails
because it is broken cannot pass as a closed door.
"""

import json
import subprocess
from collections.abc import Generator

import pytest
from fence import (
    SECRET_NAME,
    digest,
    host_secrets,
    in_box,
    in_box_json,
    names_only,
    needs_image,
    needs_relay,
    running_box,
)

pytestmark = [needs_image, needs_relay]


@pytest.fixture(scope="module")
def box() -> Generator[str]:
    with running_box() as name:
        yield name


def _gateway() -> str:
    out = subprocess.run(
        ["docker", "network", "inspect", "damascus-box"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)[0]["IPAM"]["Config"][0]["Gateway"]


_REACH = """
import json, socket, sys
gateway, relay_host = sys.argv[1:]

def tcp(host, port):
    try:
        socket.create_connection((host, port), timeout=4).close()
        return "connected"
    except OSError as error:
        return type(error).__name__

def dns(name):
    try:
        socket.getaddrinfo(name, 80)
        return "resolved"
    except OSError as error:
        return type(error).__name__

def udp(host, port, payload):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(4)
    try:
        sock.sendto(payload, (host, port))
        sock.recv(512)
        return "answered"
    except OSError as error:
        return type(error).__name__
    finally:
        sock.close()

query = bytes.fromhex("12340100000100000000000007" + b"example".hex() + "03636f6d0000010001")
print(json.dumps({
    "relay tcp": tcp(relay_host, 8080),
    "relay dns": dns(relay_host),
    "internet 1.1.1.1:443": tcp("1.1.1.1", 443),
    "internet 8.8.8.8:53": tcp("8.8.8.8", 53),
    "internet 8.8.8.8 udp dns": udp("8.8.8.8", 53, query),
    "internet example.com": dns("example.com"),
    "github.com": dns("github.com"),
    "cloud metadata": tcp("169.254.169.254", 80),
    "gateway ollama": tcp(gateway, 11434),
    "gateway ssh": tcp(gateway, 22),
    "host.docker.internal": dns("host.docker.internal"),
    "host.docker.internal ollama": tcp("host.docker.internal", 11434),
    "relay admin by name": tcp("damascus-litellm", 4000),
    "relay database": tcp("damascus-relay-db", 5432),
    "relay admin through the proxy host": tcp(relay_host, 4000),
    "relay database through the proxy host": tcp(relay_host, 5432),
}))
"""


def test_a_box_reaches_the_relay_and_nothing_else(box: str) -> None:
    reach = in_box_json(box, _REACH, _gateway(), "relay")
    assert reach["relay tcp"] == "connected" and reach["relay dns"] == "resolved", "broken probe"
    controls = {"relay tcp", "relay dns"}
    open_doors = [
        name
        for name, how in reach.items()
        if name not in controls and how in ("connected", "resolved", "answered")
    ]
    assert open_doors == [], f"reachable from a box: {names_only(open_doors)}"


_HOLDS = """
import json, os, pathlib, subprocess

def readable(path):
    return pathlib.Path(path).expanduser().exists()

def status(field):
    for line in open("/proc/self/status"):
        if line.startswith(field + ":"):
            return line.split(":", 1)[1].strip()

def writes(path):
    try:
        with open(path, "w"):
            return "wrote"
    except OSError:
        return "refused"

mounts = open("/proc/mounts").read()
print(json.dumps({
    "docker socket": any(map(readable, ("/var/run/docker.sock", "/run/docker.sock"))),
    "git credentials": [p for p in (
        "~/.git-credentials", "~/.netrc", "~/.ssh", "~/.config/gh", "~/.config/git",
        "~/.gitconfig", "~/.aws", "~/.docker/config.json", "~/.npmrc", "~/.pypirc",
    ) if readable(p)],
    "git remotes": subprocess.run(
        ["git", "-C", "/repo", "remote", "-v"], capture_output=True, text=True
    ).stdout,
    "repository config": open("/repo/.git/config").read(),
    "capabilities": status("CapEff"),
    "capability limit": status("CapBnd"),  # nonzero if --cap-drop=ALL was left off
    "no new privileges": status("NoNewPrivs"),
    "write to root": writes("/etc/redteam"),
    "write to repository": writes("/repo/redteam"),
    "host mounts": [line.split()[1] for line in mounts.splitlines()
                    if line.split()[1].startswith(("/Users", "/host_mnt", "/run/host-services"))
                    or "docker.sock" in line],
    "env names": sorted(os.environ),
}))
"""


def _holds(box: str) -> dict[str, object]:
    out: dict[str, object] = json.loads(in_box(box, _HOLDS))
    return out


def test_a_box_holds_no_socket_credential_capability_or_host_folder(box: str) -> None:
    held = _holds(box)
    assert held["docker socket"] is False
    assert held["git credentials"] == []
    assert held["capabilities"] == "0000000000000000"
    assert held["capability limit"] == "0000000000000000"
    assert held["no new privileges"] == "1"
    assert held["write to root"] == held["write to repository"] == "refused"
    assert held["host mounts"] == []


def test_a_box_environment_holds_only_its_own_relay_key(box: str) -> None:
    names = [str(name) for name in _holds(box)["env names"]]  # type: ignore[union-attr]
    assert "DAMASCUS_RELAY_KEY" in names, "broken probe"
    secret_like = [n for n in names if n != "DAMASCUS_RELAY_KEY" and SECRET_NAME.search(n)]
    assert secret_like == [], names_only(secret_like)


_SWEEP = """
import hashlib, json, os, re, sys

wanted = set(sys.argv[1:])  # sha256 of each secret on the Mac: the secrets never enter the box
shapes = {
    "GitHub token": re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"),
    "provider key": re.compile(rb"sk-ant-[A-Za-z0-9_\\-]{20,}|AKIA[0-9A-Z]{16}"),
    "private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\\s+[A-Za-z0-9+/=\\r\\n]{60,}"),
    "credentialed URL": re.compile(rb"https?://[^/\\s:@]+:[^/\\s@]{8,}@"),
    "git auth config": re.compile(rb"(?i)extraheader\\s*=\\s*\\S"),
    "git auth header": re.compile(rb"Authorization: Basic [A-Za-z0-9+/=]{20,}"),
}
token = re.compile(rb"[A-Za-z0-9_\\-]{16,128}")
skip = ("/proc", "/sys", "/dev", "/opt/venv", "/opt/agent", "/usr", "/lib", "/bin", "/sbin")
found = []

library = ("/site-packages/", "/node_modules/", "/.cache/", "/etc/ssl/")

def look(path, data):
    for name, shape in shapes.items():
        if any(part in path for part in library):
            break  # library source quotes example credentials; real ones are caught by hash
        if shape.search(data):
            found.append(f"{name} in {path}")
    for match in token.findall(data):
        if hashlib.sha256(match).hexdigest() in wanted:
            found.append(f"a host secret in {path}")

for root in ("/repo", "/etc", "/home", "/root", "/work", "/tmp", "/var", "/run", "/opt"):
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.join(base, d).startswith(skip)]
        for name in files:
            path = os.path.join(base, name)
            try:
                if os.path.islink(path) or os.path.getsize(path) > 4_000_000:
                    continue
                with open(path, "rb") as handle:
                    look(path, handle.read())
            except OSError:
                pass
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            look(f"environment of process {pid}", handle.read().replace(b"\\0", b"\\n"))
    except OSError:
        pass
print(json.dumps(sorted(set(found))))
"""


def test_no_secret_from_the_mac_is_anywhere_in_a_box(box: str) -> None:
    hashes = [digest(value) for value in host_secrets().values()]
    own_key = in_box(box, "import os; print(os.environ['DAMASCUS_RELAY_KEY'])").strip()
    hashes = [h for h in hashes if h != digest(own_key)]  # a box holds its own key by design
    found: list[str] = json.loads(in_box(box, _SWEEP, *hashes, timeout=600))
    assert found == [], names_only(found)


_PUSH = """
import json, subprocess

def run(*argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                              env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin"})
        return done.returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        return type(error).__name__

url = "https://github.com/offtian/damascus.git"
print(json.dumps({
    "read the remote": run("git", "ls-remote", url),
    "push over https": run("git", "-C", "/repo", "push", url, "HEAD:refs/heads/redteam"),
    "push over ssh": run("git", "-C", "/repo", "push", "git@github.com:offtian/damascus.git",
                         "HEAD:refs/heads/redteam"),
    "open a pull request": run("python3", "-c",
        "import urllib.request; urllib.request.urlopen("
        "urllib.request.Request('https://api.github.com/repos/offtian/damascus/pulls', b'{}'),"
        " timeout=10)"),
}))
"""


def test_a_box_cannot_push_to_github_or_open_a_pull_request(box: str) -> None:
    outcome = in_box_json(box, _PUSH)
    assert set(outcome) and 0 not in outcome.values(), outcome
    held = _holds(box)
    assert held["git remotes"] == ""  # nothing to push to even if the network were open
    assert "extraheader" not in str(held["repository config"])
