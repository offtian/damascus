"""Run boxes as hardened Docker containers that never outlive their deadline.

Each box gets its own relay key, named after the box, that expires at the same deadline. The
deadline is stored as a container label, so `reap` can find and kill boxes past it after an
orchestrator restart, and delete their keys at the same moment rather than waiting for expiry.

    uv run python -m damascus.boxes reap      # run every minute
"""

import subprocess
import sys
import time
from collections.abc import Mapping, Sequence

from damascus.contracts import MAX_BOX_MINUTES
from damascus.relay import mint_key, revoke_key

NETWORK = "damascus-box"  # internal: the relay is its only other member
LABEL = "damascus.box.deadline"

HARDENING = (
    "--user=box",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--read-only",
    "--tmpfs=/tmp:exec",  # upstream tests run helper scripts they write there
    "--tmpfs=/work:uid=1000,gid=1000,exec",
    "--pids-limit=256",
    "--memory=2g",
    "--cpus=2",
)


def start(
    name: str,
    image: str,
    argv: Sequence[str],
    models: Sequence[str],
    *,
    budget_usd: float = 1.0,
    seconds: int = MAX_BOX_MINUTES * 60,
    env: Mapping[str, str] | None = None,
) -> str:
    """Start a box and return its container id. No host folder or Docker socket is mounted."""
    deadline = int(time.time()) + seconds
    key = mint_key(seconds, budget_usd, models, alias=name)
    variables = {**(env or {}), "DAMASCUS_RELAY_KEY": key}
    try:
        return subprocess.run(
            ["docker", "run", "-d", f"--name={name}", f"--network={NETWORK}", *HARDENING]
            + [f"--label={LABEL}={deadline}"]
            + [f"--env={k}={v}" for k, v in variables.items()]
            + [image, *argv],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except subprocess.CalledProcessError:
        revoke_key(name)
        raise


def stop(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
    revoke_key(name)


def reap(now: float | None = None) -> list[str]:
    """Kill every box past its deadline and revoke its key; returns their names."""
    listed = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"label={LABEL}"]
        + ["--format", f'{{{{.Names}}}} {{{{.Label "{LABEL}"}}}}'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    cutoff = time.time() if now is None else now
    expired = [n for n, d in (line.split() for line in listed if line) if int(d) <= cutoff]
    for name in expired:
        stop(name)
    return expired


if __name__ == "__main__" and sys.argv[1:] == ["reap"]:
    for reaped in reap():
        print(f"reaped {reaped}")
