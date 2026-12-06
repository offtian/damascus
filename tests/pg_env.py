"""A throwaway Postgres cluster for tests, started on a socket in a temporary folder.

A test module makes its own session fixture from `cluster`:

    @pytest.fixture(scope="session")
    def postgres_url() -> Iterator[str]:
        with cluster() as url:
            yield url

`cluster` looks for `initdb` on the PATH, in Homebrew's keg and in Debian's
`/usr/lib/postgresql`, which is where the CI runner has it. When none exists the tests that use it
fail, they do not skip, so a runner without Postgres cannot pass quietly.
"""

import shutil
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_SEARCH = [
    "opt/homebrew/opt/postgresql@*/bin",
    "usr/local/opt/postgresql@*/bin",
    "usr/lib/postgresql/*/bin",
]


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for pattern in _SEARCH:
        for folder in sorted(Path("/").glob(pattern), reverse=True):
            if (folder / name).exists():
                return str(folder / name)
    raise FileNotFoundError(f"{name} not found: install Postgres (brew install postgresql@17)")


@contextmanager
def cluster() -> Generator[str]:
    """The connection string of an empty cluster, stopped and deleted afterwards."""
    # /tmp, not pytest's folder: a Unix socket path is limited to about 100 bytes.
    with tempfile.TemporaryDirectory(prefix="pg", dir="/tmp") as folder:
        root = Path(folder)
        data = root / "data"
        subprocess.run(
            [_bin("initdb"), "-D", str(data), "-U", "damascus", "--auth=trust", "-E", "UTF8"],
            check=True,
            capture_output=True,
        )
        options = f"-c listen_addresses= -c unix_socket_directories={root} -c fsync=off"
        log = str(root / "log")
        subprocess.run(
            [_bin("pg_ctl"), "-D", str(data), "-o", options, "-w", "-l", log, "start"],
            check=True,
            capture_output=True,
        )
        try:
            yield f"postgresql://damascus@/postgres?host={root}"
        finally:
            subprocess.run(
                [_bin("pg_ctl"), "-D", str(data), "-m", "immediate", "stop"],
                check=False,
                capture_output=True,
            )
