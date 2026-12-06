import json
import subprocess
import time
import uuid

from relay_env import CHAT, IMAGE, MODEL, RELAY, from_box, needs_relay

from damascus import boxes

pytestmark = needs_relay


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
    return from_box(key, (f"{RELAY}/v1/chat/completions", CHAT))[0]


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
