"""Every module under ``src/rhiza_task`` imports with only the core dependencies installed.

This is the file ``rhiza-task test-minimal`` looks for, and running it on this package is
the point: every other gate here, and every CI job, runs with at least the ``test`` group
installed, so a module-level ``import pytest`` or ``import hypothesis`` under ``src/`` would
pass the whole suite and then break ``uvx rhiza-task`` for every consumer (#268). ``deps``
does not catch it either, because deptry counts a group as declared.

Under plain ``pytest`` it also runs, in the full environment, where it proves nothing about
dependencies but costs nothing; the evidence is the ``test-minimal`` run, which ``ci.yml``'s
``gates`` job names.

Modules are found on disk with ``pkgutil.walk_packages`` rather than through ``__init__``,
so a new module is covered the day it is added, and a failure names the module that broke.
"""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import rhiza_task

MODULES = sorted(m.name for m in pkgutil.walk_packages(rhiza_task.__path__, "rhiza_task."))


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str) -> None:
    """The module loads without any package outside ``[project].dependencies``.

    Args:
        name: Dotted module name, found under ``src/rhiza_task``.
    """
    importlib.import_module(name)
