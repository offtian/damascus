"""What the relay's integration tests share: its secrets, a check that it is up, and a box on
the internal network to call it from."""

import json
import os
import subprocess
import urllib.request
from collections.abc import Mapping
from pathlib import Path

import pytest

SECRETS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "damascus/relay.env"
IMAGE = "damascus-spike-box"
BOX = ("docker", "run", "--rm", "-i", "--network", "damascus-box", IMAGE)  # beside the relay
MODEL = "qwen3.6:latest"
RELAY = "http://relay:8080"
CHAT: dict[str, object] = {
    "model": MODEL,
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 5,
}


def _up() -> bool:
    """True if the relay is up. Loads its secrets into the environment so tests can mint keys."""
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


needs_relay = pytest.mark.skipif(not _up(), reason="relay not running (scripts/relay.sh up)")

# Runs in the box; prints one status line per request.
_PROBE = """
import json, sys, urllib.error, urllib.request
key, *calls = sys.argv[1:]
for call in calls:
    path, body = call.split(" ", 1)
    request = urllib.request.Request(
        path, body.encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as reply:
            print(reply.status)
    except urllib.error.HTTPError as error:
        print(error.code)
    except OSError as error:
        print(type(error).__name__)
"""


def from_box(key: str, *calls: tuple[str, Mapping[str, object]]) -> list[str]:
    """The status of each (url, body) POST, made from a box with `key`."""
    args = [f"{url} {json.dumps(body)}" for url, body in calls]
    return subprocess.run(
        [*BOX, "python", "-", key, *args],
        input=_PROBE,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
