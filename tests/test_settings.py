"""The settings and the image agree: whatever a box runs, and whatever that imports, is in it."""

import ast
import re
from pathlib import Path

from damascus import settings

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "damascus"


def image_modules() -> set[str]:
    """The modules the Dockerfile copies into the agent environment."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    stage = dockerfile.split("AS agent")[1].split("\nFROM ")[0]
    return set(re.findall(r"src/damascus/(\w+)\.py", stage))


def imports_of(path: Path, package: str) -> set[str]:
    """Names of the package's own modules a file imports, at any depth."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module == package:
            found |= {alias.name for alias in node.names}
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith(f"{package}.")
        ):
            found.add(node.module.split(".")[1])
    return found


def test_settings_needs_nothing_but_the_standard_library() -> None:
    modules: set[str] = set()
    for node in ast.walk(ast.parse((SRC / "settings.py").read_text())):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    assert modules <= {"pathlib"}


def test_every_module_a_box_runs_is_in_the_image() -> None:
    copied = image_modules()
    commands = (settings.WORKER_COMMAND, settings.REVIEWER_COMMAND, settings.GATE_COMMAND)
    for command in commands:
        assert command[0] == settings.AGENT_PYTHON
        assert command[-1].removeprefix("damascus.") in copied
    assert "settings" in copied


def test_everything_those_modules_import_from_this_package_is_in_the_image() -> None:
    copied = image_modules()
    for module in copied:
        needed = imports_of(SRC / f"{module}.py", "damascus")
        assert needed <= copied, (
            f"{module} imports {sorted(needed - copied)}, which the image lacks"
        )
