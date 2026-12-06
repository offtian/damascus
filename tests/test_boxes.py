import json
import os
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

from damascus import boxes

SECRETS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "damascus/relay.env"


def _ready() -> bool:
    try:
        urllib.request.urlopen("http://127.0.0.1:4000/health/liveliness", timeout=2)
    except OSError:
        return False
    for line in SECRETS.read_text().splitlines():
        name, _, value = line.partition("=")
        os.environ.setdefault(name, value)
    return True


pytestmark = pytest.mark.skipif(
    not SECRETS.exists() or not _ready(), reason="relay not running (scripts/relay.sh up)"
)
IMAGE = "damascus-spike-box"
MODEL = "qwen3.6:latest"


def _name() -> str:
    return f"damascus-test-{uuid.uuid4().hex[:8]}"


def _inspect(name: str) -> dict[str, object]:
    out = subprocess.run(["docker", "inspect", name], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)[0]


def test_box_is_hardened() -> None:
    name = _name()
    boxes.start(name, IMAGE, ["sleep", "60"], [MODEL])
    try:
        info = _inspect(name)
        host = info["HostConfig"]
        assert isinstance(host, dict)
        assert host["CapDrop"] == ["ALL"]
        assert host["SecurityOpt"] == ["no-new-privileges"]
        assert host["ReadonlyRootfs"] is True
        assert host["NetworkMode"] == boxes.NETWORK
        assert host["Memory"] == 2 * 1024**3 and host["PidsLimit"] == 256
        assert not host["Binds"] and not info["Mounts"]  # no host folder, no Docker socket
        config = info["Config"]
        assert isinstance(config, dict) and config["User"] == "box"
    finally:
        boxes.stop(name)


def _call(key: str) -> str:
    """Status of a model call from inside a box, using a key handed to it."""
    script = (
        "import json, sys, urllib.request, urllib.error\n"
        "r = urllib.request.Request('http://relay:8080/v1/chat/completions', json.dumps("
        "{'model': sys.argv[2], 'messages': [{'role': 'user', 'content': 'hi'}], 'max_tokens': 3}"
        ").encode(), {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + sys.argv[1]})\n"
        "try:\n    print(urllib.request.urlopen(r, timeout=120).status)\n"
        "except urllib.error.HTTPError as e:\n    print(e.code)\n"
    )
    return subprocess.run(
        ["docker", "run", "--rm", "--network", boxes.NETWORK, IMAGE, "python", "-c", script]
        + [key, MODEL],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_reaper_kills_a_box_past_its_deadline_and_revokes_its_key() -> None:
    name = _name()
    boxes.start(name, IMAGE, ["sleep", "600"], [MODEL], seconds=600)
    env = subprocess.run(
        ["docker", "exec", name, "printenv", "DAMASCUS_RELAY_KEY"],
        capture_output=True,
        text=True,
        check=True,
    )
    key = env.stdout.strip()
    assert _call(key) == "200"
    assert boxes.reap(now=time.time()) == []  # not due yet
    assert name in boxes.reap(now=time.time() + 601)
    gone = subprocess.run(["docker", "inspect", name], capture_output=True, check=False)
    assert gone.returncode != 0
    assert _call(key) == "401"
