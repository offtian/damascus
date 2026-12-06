"""Log every host a Python process tries to resolve or connect to. Loaded via sitecustomize."""

import os
import socket
import sys
from pathlib import Path
from typing import Any

LOG = os.environ.get("NETLOG", "/tmp/netlog")


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event == "socket.getaddrinfo":
        target = f"{args[0]}:{args[1]}"
    elif event == "socket.connect" and args[0].family != socket.AF_UNIX:
        target = f"{args[1][0]}:{args[1][1]}"
    else:
        return
    with Path(LOG).open("a") as log:
        log.write(target + "\n")


sys.addaudithook(_hook)
