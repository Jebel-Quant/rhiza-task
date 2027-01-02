"""The pytest that the Python gates run. Registers no task."""

from __future__ import annotations

from pathlib import Path

TEST_TOOLS_FILE = Path(__file__).parent / "testtools" / "requirements.txt"
"""Where the versions ``test`` and ``coverage`` run at are written.

A requirements file and not a tuple here, because dependabot can raise it (#467).
"""

PYTEST_PINS = tuple(TEST_TOOLS_FILE.read_text(encoding="utf-8").split())
"""What ``test``, ``coverage`` and the docstring examples of ``rhiza-test`` run with.

That is pytest and its plugins, each at an exact version.
Exact for the reason ``ty_version`` in :mod:`rhiza_task.config` gives: a release of any of
them must not change a gate's verdict on an unchanged repository. They win over the version a
project locks, because uv puts ``--with`` packages in front of the project's environment.
"""
