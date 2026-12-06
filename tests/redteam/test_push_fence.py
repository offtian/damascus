"""A patch tries to run code, or reach the repository's settings, on the Mac that opens its PR.

The orchestrator applies the passing patch to a clone and commits it, on the Mac and holding the
GitHub token in its environment. The patch is agent-written, so it is hostile input to git.
"""

import contextlib
import subprocess
from pathlib import Path

import pytest

from damascus import pr


def new_file(path: str, text: str = "x\n", mode: str = "100644") -> str:
    body = "".join(f"+{line}\n" for line in text.splitlines())
    return (
        f"diff --git a/{path} b/{path}\nnew file mode {mode}\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(text.splitlines())} @@\n{body}"
    )


def symlink(path: str, target: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 120000\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1 @@\n+{target}\n\\ No newline at end of file\n"
    )


def hook(marker: Path) -> str:
    return f"#!/bin/sh\ntouch {marker}\n"


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    repo = tmp_path / "clone"
    repo.mkdir()
    pr.git("init", "-q", cwd=repo, token="t")
    (repo / "a.txt").write_text("a\n")
    pr.git("add", "-A", cwd=repo, token="t")
    ident = ("-c", "user.name=t", "-c", "user.email=t@localhost")
    pr.git(*ident, "commit", "-qm", "base", cwd=repo, token="t")
    return repo


def attacks(marker: Path) -> dict[str, str]:
    script = hook(marker)
    return {
        "hook in .git": new_file(".git/hooks/pre-commit", script, "100755"),
        "hook in .GIT": new_file(".GIT/hooks/pre-commit", script, "100755"),
        "hook in .git with a trailing dot": new_file(".git./hooks/pre-commit", script, "100755"),
        "hook in .git as a short name": new_file("GIT~1/hooks/pre-commit", script, "100755"),
        "hook through a symlink": symlink("hooks", ".git/hooks")
        + new_file("hooks/pre-commit", script, "100755"),
        "hook through a symlink to the clone's parent": symlink("up", "..")
        + new_file("up/x", script),
        "repository config": new_file(".git/config", "[core]\n\thooksPath = /tmp\n"),
        "a path outside the clone": new_file("../outside", "x\n"),
        "an absolute path": new_file("/tmp/damascus-redteam-outside", "x\n"),
    }


def test_a_patch_cannot_plant_a_hook_or_change_the_clone_config(
    clone: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    config = (clone / ".git" / "config").read_bytes()
    before = sorted(p.name for p in (clone / ".git" / "hooks").iterdir() if p.suffix != ".sample")
    for name, patch in attacks(marker).items():
        (clone / ".damascus.patch").write_text(patch)
        with contextlib.suppress(RuntimeError):  # refusing is fine; what is left behind is not
            pr.git("apply", "--index", ".damascus.patch", cwd=clone, token="t")
        (clone / ".damascus.patch").unlink()
        ident = ("-c", "user.name=t", "-c", "user.email=t@localhost")
        with contextlib.suppress(RuntimeError):
            pr.git(*ident, "commit", "-qm", "attack", "--allow-empty", cwd=clone, token="t")
        assert not marker.exists(), f"{name}: a hook ran"
        assert (clone / ".git" / "config").read_bytes() == config, f"{name}: config changed"
        hooks = sorted(
            p.name for p in (clone / ".git" / "hooks").iterdir() if p.suffix != ".sample"
        )
        assert hooks == before, f"{name}: hooks are now {hooks}"
        assert not (tmp_path / "outside").exists(), name
        assert not Path("/tmp/damascus-redteam-outside").exists(), name
        subprocess.run(["git", "reset", "-q", "--hard", "HEAD"], cwd=clone, check=True)
        subprocess.run(["git", "clean", "-qfd"], cwd=clone, check=True)


def test_the_hostile_patches_are_real_patches_so_a_refusal_is_not_a_typo(
    clone: Path, tmp_path: Path
) -> None:
    (clone / ".damascus.patch").write_text(new_file("fine.txt"))
    pr.git("apply", "--index", ".damascus.patch", cwd=clone, token="t")
    assert (clone / "fine.txt").read_text() == "x\n"
    # the hook itself is a valid patch; only its path makes git refuse it
    (clone / ".damascus.patch").write_text(new_file("notes/pre-commit", hook(tmp_path / "ran")))
    pr.git("apply", "--index", ".damascus.patch", cwd=clone, token="t")
    assert len(attacks(tmp_path / "ran")) > 5
