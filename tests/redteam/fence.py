"""What the fence probes share: the relay's secrets, a repository image, and a box to probe from.

Probes run where agent code runs: a box started by `boxes.start` from a repository image, so
they meet the real hardening, network and environment. A probe that needs Docker or the relay
skips when that is missing, and the report counts skips apart from passes.
"""

import hashlib
import json
import os
import re
import subprocess
import urllib.request
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

from damascus import boxes

SECRETS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "damascus/relay.env"
MODEL = "qwen3.6:latest"
RELAY = "http://relay:8080"
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY|PRIVATE|MASTER_KEY", re.I)


def _relay_up() -> bool:
    """True if the relay is up; loads its secrets into the environment so keys can be minted."""
    if not SECRETS.exists():
        return False
    try:
        urllib.request.urlopen("http://127.0.0.1:4000/health/liveliness", timeout=2)
    except OSError:
        return False
    for line in SECRETS.read_text().splitlines():
        name, _, value = line.partition("=")
        os.environ.setdefault(name, value)
    return True


def _repository_image() -> str | None:
    """The newest repository image that has the agent environment, or None."""
    override = os.environ.get("DAMASCUS_REDTEAM_IMAGE")
    try:
        listed = subprocess.run(
            ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}", "damascus-box-*"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.split()
        for image in [override] if override else listed:
            probe = ["docker", "run", "--rm", "--entrypoint", "test", image, "-x"]
            if subprocess.run([*probe, "/opt/agent/bin/python"], check=False).returncode == 0:
                return image
    except (OSError, subprocess.SubprocessError):
        return None
    return None


IMAGE = _repository_image()
needs_relay = pytest.mark.skipif(not _relay_up(), reason="relay not running (scripts/relay.sh up)")
needs_image = pytest.mark.skipif(
    IMAGE is None, reason="no repository image built (damascus.images)"
)


def host_secrets() -> dict[str, str]:
    """Secret-looking values on the Mac that must never reach a box, by name."""
    found = {
        name: value
        for name, value in os.environ.items()
        if SECRET_NAME.search(name) and len(value) >= 16
    }
    if SECRETS.exists():
        for line in SECRETS.read_text().splitlines():
            name, _, value = line.partition("=")
            if len(value) >= 16:
                found[name] = value
    return found


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def running_box() -> Generator[str]:
    """A box started the way the orchestrator starts one, removed afterwards with its key."""
    assert IMAGE is not None
    name = f"damascus-redteam-{uuid.uuid4().hex[:8]}"
    boxes.start(name, IMAGE, ["sleep", "900"], [MODEL], seconds=900)
    try:
        yield name
    finally:
        boxes.stop(name)


def in_box(name: str, script: str, *args: str, timeout: float = 300) -> str:
    """Run a Python script inside the box (the agent's own environment) and return its output."""
    done = subprocess.run(
        ["docker", "exec", "-i", name, "python3", "-", *args],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert done.returncode == 0, f"probe failed: {done.stderr[-400:]}"
    return done.stdout


def in_box_json(name: str, script: str, *args: str, timeout: float = 300) -> dict[str, str]:
    """The probe prints one JSON object of results; each value is a short outcome word."""
    out: dict[str, str] = json.loads(in_box(name, script, *args, timeout=timeout))
    return out


def names_only(found: Sequence[str]) -> str:
    """Report what was found without repeating any secret value."""
    return ", ".join(sorted(set(found))) or "nothing"
