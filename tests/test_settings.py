"""Settings come from the environment and are checked; the image holds whatever a box runs."""

import ast
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from damascus import boxes, fixed, settings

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


def test_fixed_values_need_nothing_but_the_standard_library() -> None:
    modules: set[str] = set()
    for node in ast.walk(ast.parse((SRC / "fixed.py").read_text())):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    assert modules <= {"pathlib"}


def test_every_module_a_box_runs_is_in_the_image() -> None:
    copied = image_modules()
    commands = (fixed.WORKER_COMMAND, fixed.REVIEWER_COMMAND, fixed.GATE_COMMAND)
    for command in commands:
        assert command[0] == fixed.AGENT_PYTHON
        assert command[-1].removeprefix("damascus.") in copied
    assert {"fixed", "settings"} <= copied


def test_the_gate_box_reads_no_settings() -> None:
    """What it accepts must not depend on the environment, so it imports only `fixed`."""
    assert imports_of(SRC / "gatebox.py", "damascus") == {"fixed"}


def test_a_value_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAMASCUS_REVIEW_MAX_TURNS", "7")
    monkeypatch.setenv("DAMASCUS_LOCAL_MODEL", "other:1")
    values = settings.Settings()
    assert (values.review_max_turns, values.local_model) == (7, "other:1")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DAMASCUS_REVIEW_SECONDS", "0"),
        ("DAMASCUS_TEMPERATURE", "3"),
        ("DAMASCUS_MAX_REPLY_TOKENS", "-1"),
        ("DAMASCUS_LOST_CALL_RETRIES", "many"),
    ],
)
def test_a_value_that_makes_no_sense_stops_the_process(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        settings.Settings()


def test_the_relay_key_is_not_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAMASCUS_RELAY_KEY", "secret")
    assert "secret" not in str(settings.box_env(settings.Settings()).values())


def test_a_box_reads_back_the_values_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = settings.Settings(review_max_tokens=1234, temperature=0.7)
    for name, value in settings.box_env(sent).items():
        monkeypatch.setenv(name, value)
    assert settings.Settings() == sent


def test_a_box_cannot_be_given_another_relay_key() -> None:
    with pytest.raises(ValueError, match="DAMASCUS_RELAY_KEY"):
        boxes.start("b", "image", [], ["m"], env={"DAMASCUS_RELAY_KEY": "mine"})


def test_settings_cannot_be_changed_after_they_are_read() -> None:
    with pytest.raises(ValidationError):
        settings.Settings().temperature = 1.0  # pyright: ignore[reportAttributeAccessIssue]


def test_everything_those_modules_import_from_this_package_is_in_the_image() -> None:
    copied = image_modules()
    for module in copied:
        needed = imports_of(SRC / f"{module}.py", "damascus")
        assert needed <= copied, (
            f"{module} imports {sorted(needed - copied)}, which the image lacks"
        )
