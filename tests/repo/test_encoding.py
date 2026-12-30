"""Every text file this package reads or writes names its encoding (#315).

Without one, Python before 3.15 uses the locale's encoding, which on Windows is commonly
cp1252. A curly quote in ``pyproject.toml`` then stopped every gate, because the config is
loaded first, and a character that did decode was silently misread.

This reads the AST rather than loading a non-ASCII file, because the default on Linux and
macOS is already UTF-8: a test of the behaviour would pass there with the encoding dropped.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest


def names_no_encoding(call: ast.Call) -> bool:
    """Say whether a call opens a file as text and leaves the encoding to the locale.

    Args:
        call: The call.

    Returns:
        True for ``read_text``, ``write_text`` or a text-mode ``open`` with no ``encoding``
        keyword. ``tarfile.open`` takes an archive rather than text, so it is not one.
    """
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name not in {"read_text", "write_text", "open"} or any(k.arg == "encoding" for k in call.keywords):
        return False
    if name != "open":
        return True
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "tarfile":
        return False
    modes = [*call.args, *(k.value for k in call.keywords if k.arg == "mode")]
    return not any(isinstance(m, ast.Constant) and m.value in {"rb", "wb", "ab", "xb"} for m in modes)


def unencoded(source: str, filename: str) -> list[str]:
    """List every text read or write in one module that names no encoding.

    A string holding a program is scanned too: ``tasks/fences.py`` writes its checker drivers
    out and runs them, and they read files of their own. Prose does not parse, and a string
    with no import in it is not a program.

    Args:
        source: The module's text.
        filename: Used only to label each offender.

    Returns:
        One ``file:line: call`` entry per offending call.
    """
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and names_no_encoding(node):
            found.append(f"{filename}:{node.lineno}: {ast.unparse(node)}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "import " in node.value:
            try:
                found += unencoded(node.value, f"{filename}:{node.lineno}: driver")
            except SyntaxError:
                continue
    return found


def test_every_text_file_names_its_encoding() -> None:
    """No call in ``src/`` or a CI script leaves the encoding to the machine it runs on.

    If this fails, pass ``encoding="utf-8"``, or open the file in binary mode.
    """
    offenders = [
        hit
        for path in [*sorted(Path("src").rglob("*.py")), *sorted(Path(".github/scripts").glob("*.py"))]
        for hit in unencoded(path.read_text(encoding="utf-8"), str(path))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("path.read_text()", True),
        ('path.read_text(errors="replace")', True),
        ("path.write_text(text)", True),
        ("path.open()", True),
        ('open(path, "w")', True),
        ('DRIVER = "import pathlib\\npathlib.Path(name).read_text()"', True),
        ('path.read_text(encoding="utf-8")', False),
        ('path.write_text(text, encoding="utf-8")', False),
        ('path.open("rb")', False),
        ('open(path, mode="wb")', False),
        ("tarfile.open(path)", False),
        ('"""Prose that says import and path.read_text()."""', False),
    ],
)
def test_the_scan_sees_each_spelling(source: str, caught: bool) -> None:
    """The scan above reports nothing, so show that it would have reported the real cases.

    Args:
        source: A line or two of Python.
        caught: Whether it should be reported.
    """
    assert bool(unencoded(source, "<snippet>")) is caught
