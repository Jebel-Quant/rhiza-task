"""A wrong value for any setting ends in one line that names it (#485).

The settings come from ``Config`` itself, so a new one is tried without anyone adding it. The
real command runs, because what is asserted is what a user sees: no traceback, and no setting
that is quietly ignored while its default applies.
"""

from __future__ import annotations

import re
from dataclasses import fields
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rhiza_task.cli import app
from rhiza_task.config import Config

KINDS = {field.name: str(field.type) for field in fields(Config) if field.name != "root"}

WRONG = {
    "str": ["1", "true", "nan", "1979-05-27", "[]", "{ a = 1 }"],
    "int": ['"many"', "true", "nan", "inf", "1979-05-27", "[]", "{ a = 1 }"],
    "bool": ['"maybe"', "2", "nan", "1979-05-27", "[]", "{ a = 1 }"],
    "tuple[str, ...]": ["1", "true", "nan", "1979-05-27", "[1]", "[[]]", "{ a = 1 }"],
}
"""TOML values that do not fit each type."""

FILES = ("rhiza.toml", "pyproject.toml", "Cargo.toml")


def complaint(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run a command that needs the settings, and return the one line it stops with.

    Args:
        root: The repository.
        monkeypatch: pytest's patcher.

    Returns:
        The line on standard error.
    """
    monkeypatch.chdir(root)
    result = CliRunner().invoke(app, ["print", "strict"])
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    lines = result.stderr.splitlines()
    assert len(lines) == 1, result.stderr
    return lines[0]


def test_every_type_a_setting_has_is_tried() -> None:
    """A setting of a new type needs its own wrong values."""
    assert set(KINDS.values()) == set(WRONG)


@pytest.mark.parametrize("name", sorted(KINDS))
def test_a_wrong_value_is_reported_by_name(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No wrong type gets past, or ends in a traceback.

    Args:
        name: The setting.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """
    for value in WRONG[KINDS[name]]:
        (tmp_path / "rhiza.toml").write_text(f"{name} = {value}\n", encoding="utf-8")
        assert re.match(rf"{name}\b", complaint(tmp_path, monkeypatch)), value


@pytest.mark.parametrize("file", FILES)
@pytest.mark.parametrize("data", [b"\xff", b"strict = ", b"tool = 1", b"[tool]\nrhiza-task = 1"])
def test_a_broken_file_is_reported_by_name(
    file: str, data: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message says which file to open.

    Args:
        file: The settings file.
        data: Its content.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """
    (tmp_path / file).write_bytes(data)
    assert file in complaint(tmp_path, monkeypatch)
