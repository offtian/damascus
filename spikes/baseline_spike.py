"""Can a baseline coding agent fix the sample repository with only the relay reachable?

Runs inside a box. Usage: baseline_spike.py mini|openhands MODEL
Prints one JSON line: exit code, test result, and every host the agent's Python processes tried.
The host list misses native HTTP clients and the shell commands an agent spawns.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from sample import PROMPT, TESTS, write_repo

RELAY = "http://relay:8080/v1"
REPO = Path("/work/repo")
NETLOG = Path("/tmp/netlog")


def command(agent: str, model: str) -> tuple[list[str], dict[str, str]]:
    if agent == "mini":
        env = {
            "OPENAI_API_BASE": RELAY,
            "OPENAI_API_KEY": os.environ["DAMASCUS_RELAY_KEY"],
            "MSWEA_CONFIGURED": "true",
            "MSWEA_SILENT_STARTUP": "1",
            "MSWEA_COST_TRACKING": "ignore_errors",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }
        argv = ["mini", "-m", f"openai/{model}", "-t", PROMPT, "--yolo", "--exit-immediately"]
        return [*argv, "-l", "0"], env
    env = {
        "LLM_BASE_URL": RELAY,
        "LLM_API_KEY": os.environ["DAMASCUS_RELAY_KEY"],
        "LLM_MODEL": f"openai/{model}",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    return ["openhands", "--headless", "--override-with-envs", "-t", PROMPT], env


def main() -> None:
    agent, model = sys.argv[1], sys.argv[2]
    write_repo(REPO)
    subprocess.run(["git", "init", "-q"], cwd=REPO, check=True)
    argv, env = command(agent, model)
    path = f"/opt/{agent}/bin:{os.environ['PATH']}"
    started = time.monotonic()
    try:
        done = subprocess.run(
            argv,
            cwd=REPO,
            env={**os.environ, **env, "HOME": "/work", "PATH": path},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=480,
            check=False,
        )
        code, output = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired as exc:
        code, output = None, str(exc)
    tests = subprocess.run(
        [f"/opt/{agent}/bin/python", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=REPO,
        capture_output=True,
        check=False,
    )
    hosts = sorted(set(NETLOG.read_text().split())) if NETLOG.exists() else []
    result = {
        "agent": agent,
        "model": model,
        "exit_code": code,
        "tests_pass": tests.returncode == 0,
        "tests_untouched": (REPO / "test_calc.py").read_text() == TESTS,
        "wall_seconds": round(time.monotonic() - started, 1),
        "hosts": hosts,
        "output_tail": output[-1500:],
    }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
