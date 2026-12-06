"""Build the image a box runs a repository from, and check that it works offline.

One image per (repository, commit). The build clones the commit, installs its lockfile, fetches
the tools its tests download on first use, and runs the whole suite once; that run's result stays
in the image. `offline_passed` runs the suite again with no network, so a test that reaches for
the internet shows up as a difference from `baseline_passed`.

The GitHub token reaches the build as a BuildKit secret read by the clone step only. It is
passed through the environment, never on a command line, and ends up in no layer.

    uv run python -m damascus.images owner/repo <40-character commit>   # token from $GITHUB_TOKEN
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from damascus.boxes import HARDENING

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / "data" / "builds"
# No network, and /repo on an anonymous volume that is removed with the container.
_OFFLINE = ("--network=none", "--volume=/repo", *HARDENING)
_PASSED = re.compile(r"^PASSED (.+)$", re.MULTILINE)  # ids can hold spaces


def image_name(repo: str, commit: str) -> str:
    return f"damascus-box-{repo.replace('/', '-').lower()}:{commit[:12]}"


def build(repo: str, commit: str, token: str | None = None) -> str:
    """Build the image unless it exists; the build log is kept under data/builds."""
    image = image_name(repo, commit)
    present = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, check=False
    )
    if present.returncode == 0:
        return image
    secret = ["--secret", "id=github_token,env=DAMASCUS_GITHUB_TOKEN"] if token else []
    args = [f"--build-arg=REPO={repo}", f"--build-arg=COMMIT={commit}", f"--tag={image}"]
    done = subprocess.run(
        ["docker", "build", "--progress=plain", "--target=repo", *secret, *args, str(ROOT)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "DAMASCUS_GITHUB_TOKEN": token or ""},
    )
    LOGS.mkdir(parents=True, exist_ok=True)
    log = LOGS / f"{image.replace(':', '-')}.log"
    log.write_text(done.stdout + done.stderr)
    if done.returncode != 0:
        raise RuntimeError(f"docker build failed; log: {log}")
    return image


def passed_ids(pytest_output: str) -> frozenset[str]:
    """Test ids pytest reported as passed in a `-rA` run; skips and failures do not count."""
    return frozenset(_PASSED.findall(pytest_output))


def baseline_passed(image: str) -> frozenset[str]:
    """What the build-time run passed."""
    return passed_ids(_run(image, "cat", "/opt/baseline/pytest.txt"))


def offline_passed(image: str) -> frozenset[str]:
    """What the same suite passes in a hardened box with no network."""
    return passed_ids(_run(image, "pytest", "-p", "no:cacheprovider", "-q", "-rA", check=False))


def _run(image: str, *argv: str, check: bool = True) -> str:
    return subprocess.run(
        ["docker", "run", "--rm", *_OFFLINE, image, *argv],
        capture_output=True,
        text=True,
        check=check,
        timeout=1800,
    ).stdout


if __name__ == "__main__":
    name = build(sys.argv[1], sys.argv[2], os.environ.get("GITHUB_TOKEN"))
    before, after = baseline_passed(name), offline_passed(name)
    print(f"{name}: {len(before)} passed at build, {len(after)} offline")
    print(f"log: {LOGS / (name.replace(':', '-') + '.log')}")
    sys.exit(0 if before == after else f"differ: {sorted(before ^ after)}")
