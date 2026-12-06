"""The workflow that runs on agent branches stays read-only and holds no secrets."""

import re
from pathlib import Path

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"


def code_of(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_every_workflow_is_read_only_and_secret_free() -> None:
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert files
    for path in files:
        code = code_of(path)
        assert re.search(r"^permissions:\n  contents: read\n(?!  )", code, re.M), path
        assert "write" not in code, path
        assert "secrets" not in code, path
        assert "pull_request_target" not in code, path
        # actions are pinned to a commit, not a tag that can move
        for ref in re.findall(r"uses:\s*\S+@(\S+)", code):
            assert re.fullmatch(r"[0-9a-f]{40}", ref), (path, ref)
