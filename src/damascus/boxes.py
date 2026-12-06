"""Run boxes as hardened Docker containers that never outlive their deadline.

Each box gets its own relay key, named after the box, that expires at the same deadline. The
deadline is stored as a container label, so `reap` can find and kill boxes past it after an
orchestrator restart, and delete their keys at the same moment rather than waiting for expiry.

    uv run python -m damascus.boxes reap      # run every minute
"""

import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence

from damascus.contracts import MAX_BOX_MINUTES
from damascus.relay import mint_key, month_spend, revoke_key

NETWORK = "damascus-box"  # internal: the relay is its only other member
LABEL = "damascus.box.deadline"
LOCAL_LABEL = "damascus.box.local"  # set on boxes whose models run on this Mac

MAX_LOCAL_BOXES = 2  # one Ollama model plus more boxes than this exhausts the Mac's memory
MONTHLY_BUDGET_USD = 50.0  # hosted spend ceiling
HOSTED_MODELS = frozenset({"claude-sonnet-5-5"})
_starting = threading.Lock()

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


class BudgetExhausted(Exception):
    """The month's hosted-model budget is spent."""


class NoFreeSlot(Exception):
    """Every local-model slot is busy."""


def _running_local() -> int:
    out = subprocess.run(
        ["docker", "ps", "--filter", f"label={LOCAL_LABEL}", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return len(out.split())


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
    """Start a box and return its container id. No host folder or Docker socket is mounted.

    `env` is set in the box next to its relay key; it must not hold a secret of the caller's.
    Naming the relay key is refused, since Docker would let the later value replace the minted one.

    A box that uses a local model is refused while MAX_LOCAL_BOXES are already running.
    A box that uses a hosted model gets a key capped at what is left of the month's budget,
    and is refused once nothing is left.
    """
    if "DAMASCUS_RELAY_KEY" in (env or {}):
        raise ValueError("env may not set DAMASCUS_RELAY_KEY; the backend mints it")
    local = any(m not in HOSTED_MODELS for m in models)
    if any(m in HOSTED_MODELS for m in models):
        left = MONTHLY_BUDGET_USD - month_spend()
        if left <= 0:
            raise BudgetExhausted(f"${MONTHLY_BUDGET_USD:.2f} a month is spent")
        # Each key's cap is checked on its own, so boxes started together can spend more than
        # what is left of the month's budget. Reserving each running key's unspent budget
        # would close the gap.
        budget_usd = min(budget_usd, left)
    with _starting:  # count and run together, or two starts could both pass the count
        if local and _running_local() >= MAX_LOCAL_BOXES:
            raise NoFreeSlot(f"{MAX_LOCAL_BOXES} local-model boxes are already running")
        return _run(name, image, argv, models, budget_usd, seconds, local, env or {})


def _run(
    name: str,
    image: str,
    argv: Sequence[str],
    models: Sequence[str],
    budget_usd: float,
    seconds: int,
    local: bool,
    env: Mapping[str, str],
) -> str:
    deadline = int(time.time()) + seconds
    key = mint_key(seconds, budget_usd, models, alias=name)
    try:
        return subprocess.run(
            ["docker", "run", "-d", f"--name={name}", f"--network={NETWORK}", *HARDENING]
            + [f"--label={LABEL}={deadline}"]
            + ([f"--label={LOCAL_LABEL}=1"] if local else [])
            + [f"--env=DAMASCUS_RELAY_KEY={key}"]
            + [f"--env={name}={value}" for name, value in env.items()]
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


_NAME_AND_DEADLINE = f'{{{{.Names}}}} {{{{.Label "{LABEL}"}}}}'


def reap(now: float | None = None) -> list[str]:
    """Kill every box past its deadline and revoke its key; returns their names."""
    listed = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"label={LABEL}", "--format", _NAME_AND_DEADLINE],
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
