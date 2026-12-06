"""Build the eval set from the seed repository's merged pull requests.

A PR is kept if it changes source and tests, its tests fail on the parent commit and pass
on the merge commit, three runs each. The runs happen in an offline box built from the
lockfile at the parent. Upstream code only ever runs in builds and boxes.

    uv run python -m damascus.evalset build [--limit N] [--jobs N]
    uv run python -m damascus.evalset export

`build` adds a line per PR to data/validations.jsonl and skips PRs already there, so it can be
stopped and rerun. `export` writes a task folder for each kept PR. Its image is
`damascus-task:<pr>`, built with
`docker build --target task --build-arg LOCK_AT=<base> --build-arg BASE_COMMIT=<base>`.
"""

import argparse
import json
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import StringConstraints, ValidationError

from damascus.contracts import Frozen

REPO = "openai/openai-agents-python"
# Later than the June 2026 training cutoff of the newest model under evaluation.
SPLIT_DATE = "2026-07-01"
RUNS = 3
ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "data" / "validations.jsonl"
TASKS = ROOT / "data" / "tasks"
HISTORY_IMAGE = "damascus-seed-history"
MARKER = "@@outcomes "

Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class Candidate(Frozen):
    pr: int
    base: Sha
    merge: Sha
    merged_at: str  # ISO 8601, committer date of the merge commit
    lock: Sha  # blob id of uv.lock, shared by base and merge
    test_files: tuple[str, ...]  # test modules to run, as they exist at the merge commit


class Status(StrEnum):
    ACCEPTED = "ACCEPTED"
    NOTHING_FLIPS = "NOTHING_FLIPS"  # no test goes from not passing to passing
    FAILS_AFTER = "FAILS_AFTER"  # a test of the changed modules fails or flakes on the merge
    NO_OUTCOMES = "NO_OUTCOMES"  # the box timed out, crashed or printed nothing readable
    NO_IMAGE = "NO_IMAGE"  # the locked dependencies would not install


class Validation(Frozen):
    candidate: Candidate
    status: Status
    fail_to_pass: tuple[str, ...] = ()
    pass_to_pass: tuple[str, ...] = ()


class Outcomes(Frozen):
    """Per run, the outcome of each test id: "passed", "failed" or "skipped"."""

    before: list[dict[str, str]]
    after: list[dict[str, str]]


def parse_log(log: str) -> list[Candidate]:
    """Candidates from `git log --first-parent --format=@... --raw`, newest first."""
    found: list[Candidate] = []
    for block in filter(None, log.split("\n@")):
        header, *lines = block.lstrip("@").splitlines()
        merge, base, merged_at, subject = header.split(" ", 3)
        number = re.search(r"\(#(\d+)\)$", subject)
        changes = [line.split("\t") for line in lines if line.startswith(":")]
        paths = {path: meta.split()[4] for meta, path in changes}  # path -> A, M or D
        tests = tuple(
            path
            for path, kind in paths.items()
            if kind != "D" and re.fullmatch(r"tests/(.*/)?test_[^/]*\.py", path)
        )
        source = any(p.startswith("src/") and p.endswith(".py") for p in paths)
        if number and tests and source and "uv.lock" not in paths:
            found.append(
                Candidate(
                    pr=int(number[1]),
                    base=base,
                    merge=merge,
                    merged_at=merged_at,
                    lock="0" * 40,
                    test_files=tests,
                )
            )
    return found


def classify(candidate: Candidate, outcomes: Outcomes) -> Validation:
    before, after = outcomes.before, outcomes.after
    # an empty run is a timeout or crash, which would otherwise read as "nothing passed"
    if len(before) != RUNS or len(after) != RUNS or not all(before) or not all(after):
        return Validation(candidate=candidate, status=Status.NO_OUTCOMES)
    ids = set[str]().union(*after)
    stable = {i for i in ids if all(run.get(i) == "passed" for run in after)}
    skipped = {i for i in ids if all(run.get(i) == "skipped" for run in after)}
    if ids - stable - skipped:
        return Validation(candidate=candidate, status=Status.FAILS_AFTER)
    flips = {i for i in stable if all(run.get(i) != "passed" for run in before)}
    keeps = {i for i in stable if all(run.get(i) == "passed" for run in before)}
    if not flips:
        return Validation(candidate=candidate, status=Status.NOTHING_FLIPS)
    return Validation(
        candidate=candidate,
        status=Status.ACCEPTED,
        fail_to_pass=tuple(sorted(flips)),
        pass_to_pass=tuple(sorted(keeps)),
    )


def _docker(*args: str, stdin: str | None = None, timeout: float | None = None) -> str:
    done = subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, text=True, timeout=timeout, check=True
    )
    return done.stdout


def _git(*args: str) -> str:
    return _docker("run", "--rm", "--network", "none", HISTORY_IMAGE, "git", "-C", "/seed", *args)


def candidates() -> list[Candidate]:
    log = _git(
        "log",
        "--first-parent",
        "--diff-merges=first-parent",
        "--no-renames",
        "--raw",
        f"--since={SPLIT_DATE}T00:00:00Z",
        "--format=@%H %P %cI %s",
    )
    # %P lists every parent; only the first is the commit the PR landed on.
    log = re.sub(r"^(@\w{40} \w{40})(?: \w{40})+", r"\1", log, flags=re.MULTILINE)
    found = parse_log(log)
    locks = _docker(
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        HISTORY_IMAGE,
        "git",
        "-C",
        "/seed",
        "cat-file",
        "--batch-check=%(objectname)",
        stdin="".join(f"{c.base}:uv.lock\n" for c in found),
    ).split()
    return [c.model_copy(update={"lock": lock}) for c, lock in zip(found, locks, strict=True)]


def _image(candidate: Candidate) -> str:
    return f"damascus-seed:{candidate.lock[:12]}"


def _docker_build(*args: str) -> None:
    _docker("build", "-q", *args, str(ROOT), timeout=900)


_BOX_FLAGS = (
    "--network=none",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--read-only",
    "--tmpfs=/tmp:exec",  # upstream tests run helper scripts they write there
    "--tmpfs=/work:uid=1000,gid=1000,exec",
    "--pids-limit=256",
    "--memory=2g",
    "--cpus=2",
)

# Runs inside the box. The test modules are taken from the merge commit for both halves.
_BOX_SCRIPT = """
import json, os, subprocess, sys, xml.etree.ElementTree as ET
base, merge, runs, marker, *files = sys.argv[1:]
os.environ.update(HOME="/tmp", PYTHONPATH="/work/repo/src",
                  PATH="/opt/venv/bin:" + os.environ["PATH"])

def git(*args):
    subprocess.run(["git", "-C", "/work/repo", *args], check=True, capture_output=True)

def run():
    report = "/tmp/report.xml"
    if os.path.exists(report):
        os.remove(report)
    try:
        subprocess.run(["pytest", "-p", "no:cacheprovider", "-q", "-o", "junit_family=xunit1",
                        f"--junitxml={report}", *files],
                       cwd="/work/repo", capture_output=True, timeout=300)
        cases = ET.parse(report).iter("testcase")
    except (subprocess.TimeoutExpired, OSError, ET.ParseError):
        return {}
    out = {}
    for case in cases:
        tags = {child.tag for child in case}
        state = ("failed" if tags & {"failure", "error"}
                 else "skipped" if "skipped" in tags else "passed")
        # rebuild the pytest node id; a module that fails to collect has no file attribute
        path, owner = case.get("file", ""), case.get("classname", "")
        classes = owner.removeprefix(path.removesuffix(".py").replace("/", ".")).strip(".")
        parts = [path or owner, *filter(None, classes.split(".")), case.get("name", "")]
        name = "::".join(parts)
        out[name] = "failed" if out.get(name) == "failed" else state
    return out

subprocess.run(["git", "clone", "-q", "--shared", "/seed", "/work/repo"],
               check=True, capture_output=True)
git("checkout", "-q", base)
git("checkout", "-q", merge, "--", "tests")
before = [run() for _ in range(int(runs))]
git("reset", "-q", "--hard")
git("clean", "-qfdx")
git("checkout", "-q", merge)
after = [run() for _ in range(int(runs))]
print(marker + json.dumps({"before": before, "after": after}))
"""


def validate(candidate: Candidate) -> Validation:
    name = f"damascus-evalset-{candidate.pr}"
    try:
        out = _docker(
            "run",
            "--rm",
            "-i",
            f"--name={name}",
            *_BOX_FLAGS,
            _image(candidate),
            "python",
            "-",
            candidate.base,
            candidate.merge,
            str(RUNS),
            MARKER,
            *candidate.test_files,
            stdin=_BOX_SCRIPT,
            timeout=2000,  # six runs of at most 300 s each, plus checkout
        )
        line = next(line for line in reversed(out.splitlines()) if line.startswith(MARKER))
        outcomes = Outcomes.model_validate_json(line.removeprefix(MARKER))
    except (subprocess.SubprocessError, StopIteration, ValidationError):
        # a timed-out `docker run` leaves its container behind
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        return Validation(candidate=candidate, status=Status.NO_OUTCOMES)
    return classify(candidate, outcomes)


def load(path: Path = RESULTS) -> list[Validation]:
    if not path.exists():
        return []
    return [Validation.model_validate_json(line) for line in path.read_text().splitlines() if line]


def _record(results: Iterable[Validation]) -> None:
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as sink:
        for result in results:
            sink.write(result.model_dump_json() + "\n")
            sink.flush()
            c = result.candidate
            print(f"#{c.pr} {c.merged_at[:10]} {result.status} {len(result.fail_to_pass)} flip")


def build(limit: int | None, jobs: int) -> None:
    _docker_build("--target", "seed-history", "-t", HISTORY_IMAGE)
    done = {v.candidate.merge for v in load()}
    todo = [c for c in candidates() if c.merge not in done][:limit]
    by_lock: dict[str, list[Candidate]] = {}
    for c in todo:
        by_lock.setdefault(c.lock, []).append(c)
    print(f"{len(todo)} candidates over {len(by_lock)} lockfiles")
    with ThreadPoolExecutor(jobs) as pool:
        for group in by_lock.values():
            try:
                _docker_build(
                    "--target",
                    "seed",
                    "--build-arg",
                    f"LOCK_AT={group[0].base}",
                    "-t",
                    _image(group[0]),
                )
            except subprocess.SubprocessError:
                _record(Validation(candidate=c, status=Status.NO_IMAGE) for c in group)
                continue
            _record(f.result() for f in as_completed([pool.submit(validate, c) for c in group]))
            # about 1.5 GB each and there are about a hundred; export rebuilds the ones it needs
            subprocess.run(["docker", "rmi", _image(group[0])], capture_output=True, check=False)


def task_files(
    result: Validation, title: str, body: str, patches: Mapping[str, str]
) -> dict[str, str]:
    """A Harbor task directory, without the verifier script that scores a run."""
    c = result.candidate
    description = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()
    toml = "\n".join(
        [
            'schema_version = "1.4"',
            "",
            "[task]",
            f'name = "damascus/openai-agents-python-{c.pr}"',
            "",
            "[metadata]",
            f'base_commit = "{c.base}"',
            f'merge_commit = "{c.merge}"',
            f'merged_at = "{c.merged_at}"',
            f"merged_at_unix = {int(datetime.fromisoformat(c.merged_at).timestamp())}",
            "",
            "[environment]",
            f'docker_image = "damascus-task:{c.pr}"',
            'network_mode = "no-network"',
            "",
        ]
    )
    expected = {"fail_to_pass": result.fail_to_pass, "pass_to_pass": result.pass_to_pass}
    return {
        "task.toml": toml,
        "instruction.md": f"# {title}\n\n{description}\n",
        "solution/solution.patch": patches["solution"],
        "solution/solve.sh": '#!/bin/sh\nset -e\ngit apply "$(dirname "$0")/solution.patch"\n',
        "tests/tests.patch": patches["tests"],
        "tests/expected.json": json.dumps(expected, indent=1) + "\n",
    }


def export() -> None:
    accepted = [v for v in load() if v.status is Status.ACCEPTED]
    shutil.rmtree(TASKS, ignore_errors=True)
    written = 0
    for result in accepted:
        c = result.candidate
        pr = json.loads(
            subprocess.run(
                ["gh", "api", f"repos/{REPO}/pulls/{c.pr}"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        if pr["created_at"] < SPLIT_DATE:
            continue  # opened before the split, so its diff was public before the cutoff
        diff = ("diff", "--binary", "--no-renames", c.base, c.merge, "--")
        patches = {
            "solution": _git(*diff, ".", ":(exclude)tests"),
            "tests": _git(*diff, "tests"),
        }
        for name, text in task_files(result, pr["title"], pr["body"] or "", patches).items():
            path = TASKS / f"openai-agents-python-{c.pr}" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        written += 1
    print(f"{written} of {len(accepted)} accepted PRs written to {TASKS}")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    building = commands.add_parser("build")
    building.add_argument("--limit", type=int)
    building.add_argument("--jobs", type=int, default=5)
    commands.add_parser("export")
    args = parser.parse_args(argv)
    if args.command == "build":
        build(args.limit, args.jobs)
    else:
        export()


if __name__ == "__main__":
    main()
