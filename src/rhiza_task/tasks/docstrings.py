"""The examples in docstrings, which ``rhiza-test`` runs in a Python project.

Registers no task, like :mod:`~rhiza_task.tasks.fences`, and has the same shape: one public
``check`` that takes its gate's whole body.
"""

from __future__ import annotations

import os
from glob import glob
from pathlib import Path

from ..config import Config
from ..spec import Failed
from ..uv import uv_run
from .pins import PYTEST_PINS

DOCTEST_ARGS = (
    "--doctest-modules",
    # Otherwise a `test_*.py` in these folders would be run as a test.
    "-o",
    "python_files=",
    "-o",
    "doctest_optionflags=ELLIPSIS NORMALIZE_WHITESPACE",
    # A package without an `__init__.py` at its top, and two modules of the same name.
    "--import-mode=importlib",
    "-o",
    "consider_namespace_packages=true",
    # A module for an optional package that is not installed is a skip, which `-rs` names.
    "--doctest-ignore-import-errors",
    "-rs",
)
"""How pytest runs the examples in docstrings, and nothing else."""

PYTEST_NO_TESTS = 5
"""pytest's status when it collected nothing."""


def check(cfg: Config) -> None:
    """Run the examples in the docstrings of a Python project.

    Here and not in ``test``, where the options would change how a project's own
    suite is collected.

    The source folders are on ``PYTHONPATH``, because a script may import the one beside it.
    ``RHIZA_DOCTEST_EXCLUDE`` still names the files that are data, such as templates.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When an example does not give the output it shows, or a module does not compile.
    """
    if "python" not in cfg.layers:
        return
    folders = [name for name in cfg.source_folders if any((cfg.root / name).rglob("*.py"))]
    if not folders:
        print(f"[INFO] no *.py below {cfg.source_folder!r}, so no docstring to read examples from")
        return
    paths = [*(str(cfg.root / name) for name in folders), os.environ.get("PYTHONPATH", "")]
    code = uv_run(
        "pytest",
        *DOCTEST_ARGS,
        *_left_out(cfg.root),
        *folders,
        cwd=cfg.root,
        withs=PYTEST_PINS,
        check=False,
        env={"PYTHONPATH": os.pathsep.join(filter(None, paths))},
    )
    if code == PYTEST_NO_TESTS:
        print("[INFO] no docstring has an example")
    elif code:
        raise Failed(code, "an example in a docstring failed")


def _left_out(root: Path) -> list[str]:
    """Return an option for each path ``RHIZA_DOCTEST_EXCLUDE`` names.

    Args:
        root: The repository root, which its patterns are relative to.

    Returns:
        The ``--ignore`` options. An entry that matches nothing gives none.
    """
    entries = os.environ.get("RHIZA_DOCTEST_EXCLUDE", "").split()
    return [f"--ignore={path}" for entry in entries for path in sorted(glob(entry, root_dir=root, recursive=True))]
