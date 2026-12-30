r"""The four layering rules, asserted over the tree rather than by a grep someone has to run.

Rule 4 says no underscore-prefixed name crosses a module boundary, and CLAUDE.md says it
holds in ``tests/`` as well as ``src/``, because its reason is about callers rather than
layers. CLAUDE.md used to check it with a grep, ``from \.{1,2}[a-z_.]* import .*\b_[a-z]``.
That needs a leading dot, so it matched only *relative* imports. It caught #118's
``from .conftest import _task_modules``, but it could not see how a test normally reaches
``src/``, which is an absolute ``from rhiza_task.config import _coerce``. Two such imports
went unnoticed from the initial import until #224.

So this reads the AST, as ``test_uv.py`` does for process starters. A grep cannot tell an
import from a docstring that mentions one, and it has to be told every spelling in advance.

Rules 1 to 3 -- no upward import, no cycle, no import inside a function -- were held by
discipline until #443. They cover ``src/`` only, for the reasons CLAUDE.md gives.
"""

from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import pytest

SCANNED = ("src", "tests")
"""Both trees rule 4 covers. ``src/`` imports relatively, ``tests/`` mostly absolutely."""


LAYERS = {"settings": 0, "config": 1, "spec": 1, "uv": 2, "tasks": 3, "runner": 4, "cli": 5, "__main__": 6}
"""Each part of the package by layer. An import may only go to a lower number."""

PACKAGE = Path("src/rhiza_task")


def runtime_nodes(tree: ast.AST) -> list[ast.AST]:
    """Walk a module without what only a type checker reads.

    Args:
        tree: The parsed module.

    Returns:
        Every node outside an ``if TYPE_CHECKING:`` body.
    """
    found: list[ast.AST] = []
    queue = [tree]
    while queue:
        node = queue.pop()
        found.append(node)
        guarded = isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING")
        queue.extend(node.orelse if guarded else ast.iter_child_nodes(node))
    return found


def imported_modules(source: str, module: str) -> set[str]:
    """List the modules of this package that one module imports when it runs.

    Args:
        source: The module's text.
        module: Its name below ``rhiza_task``, such as ``tasks.go``.

    Returns:
        Names in the same form. ``from . import x`` counts as importing ``x``.
    """
    found = set()
    for node in runtime_nodes(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            parents = ["rhiza_task", *module.split(".")][: -node.level] if node.level else []
            base = ".".join([*parents, *filter(None, [node.module])])
            named = base in {"rhiza_task", "rhiza_task.tasks"}
            targets = [f"{base}.{alias.name}" for alias in node.names] if named else [base]
        else:
            continue
        found |= {name.removeprefix("rhiza_task.") for name in targets if name.startswith("rhiza_task.")}
    return {name for name in found if name.split(".")[0] in LAYERS}


def upward_imports(module: str, imported: set[str]) -> set[str]:
    """Pick out the imports that do not go to a lower layer.

    Args:
        module: The importing module.
        imported: What it imports.

    Returns:
        The offending names. Modules in ``tasks/`` may import each other.
    """
    layer = module.split(".")[0]
    return {
        name
        for name in imported
        if LAYERS[name.split(".")[0]] >= LAYERS[layer] and not (layer == "tasks" and name.startswith("tasks."))
    }


def local_imports(source: str) -> list[int]:
    """List the lines that import something inside a function.

    Args:
        source: The module's text.

    Returns:
        The line numbers.
    """
    return sorted(
        {
            inner.lineno
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            for inner in ast.walk(node)
            if isinstance(inner, ast.Import | ast.ImportFrom)
        }
    )


def sources() -> dict[str, str]:
    """Read every module of the package.

    Returns:
        The text by module name, without the two ``__init__`` files, which import nothing here.
    """
    return {
        ".".join(path.relative_to(PACKAGE).with_suffix("").parts): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE.rglob("*.py"))
        if path.name != "__init__.py"
    }


def test_every_module_has_a_layer() -> None:
    """A new top-level module is given its place in ``LAYERS``, rather than being left out."""
    assert {name.split(".")[0] for name in sources()} == set(LAYERS)


def test_no_module_imports_an_upper_layer() -> None:
    """Rule 1. If this fails, move the shared code down; do not renumber the layers."""
    offenders = {name: upward_imports(name, imported_modules(text, name)) for name, text in sources().items()}
    assert {name: found for name, found in offenders.items() if found} == {}


def test_there_are_no_import_cycles() -> None:
    """Rule 2. Only modules in ``tasks/`` may import a sibling, so only they could form one."""
    graph = {name: imported_modules(text, name) for name, text in sources().items()}
    assert graph["tasks.quality"] >= {"config", "spec", "uv", "tasks.fences"}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        pytest.fail(f"import cycle: {' -> '.join(exc.args[1])}")


def test_no_function_imports_anything() -> None:
    """Rule 3. An import inside a function hides a cycle that would otherwise crash at once."""
    offenders = {name: local_imports(text) for name, text in sources().items()}
    assert {name: lines for name, lines in offenders.items() if lines} == {}


@pytest.mark.parametrize(
    ("module", "source", "upward"),
    [
        ("uv", "from .runner import Run", {"runner"}),
        ("config", "from .spec import Task", {"spec"}),
        ("settings", "from .config import Config", {"config"}),
        ("config", "from . import settings", set()),
        ("tasks.go", "from .. import cli", {"cli"}),
        ("tasks.go", "import rhiza_task.runner", {"runner"}),
        ("tasks.go", "from rhiza_task.runner import Run", {"runner"}),
        ("spec", "if TYPE_CHECKING:\n    from .config import Config", set()),
        ("tasks.go", "from .quality import install_hooks\nfrom ..uv import tool", set()),
        ("cli", "from . import __version__, runner", set()),
    ],
)
def test_the_layer_check_sees_each_spelling(module: str, source: str, upward: set[str]) -> None:
    """The scan above reports nothing, so show that it would have.

    Args:
        module: The importing module.
        source: Its imports.
        upward: Which of them break rule 1.
    """
    assert upward_imports(module, imported_modules(source, module)) == upward


def test_a_local_import_is_seen() -> None:
    """A function's import is found, and one at module level is not."""
    assert local_imports("import os\n\ndef f():\n    if os:\n        from .uv import tool\n") == [5]


def is_internal(node: ast.ImportFrom) -> bool:
    """Say whether an import reads from this package or from a sibling test module.

    Rule 4 is about this package's own boundaries. A third-party private name is that
    project's business, so ``from _pytest…`` and the like are left alone.

    Args:
        node: The ``from … import …`` statement.

    Returns:
        True for a relative import, or an absolute one from ``rhiza_task`` or ``tests``.
    """
    module = node.module or ""
    return node.level > 0 or module.split(".")[0] in {"rhiza_task", "tests"}


def private_imports(source: str, filename: str) -> list[str]:
    """List every internal import of an underscore-prefixed name in one module.

    Dunder names such as ``__version__`` are public by convention and are not counted.

    Args:
        source: The module's text.
        filename: Used only to label each offender.

    Returns:
        One ``file:line: from module import name`` entry per offending name.
    """
    return [
        f"{filename}:{node.lineno}: from {'.' * node.level}{node.module or ''} import {alias.name}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and is_internal(node)
        for alias in node.names
        if alias.name.startswith("_") and not alias.name.startswith("__")
    ]


def test_no_private_name_crosses_a_module_boundary() -> None:
    """No module in ``src/`` or ``tests/`` imports another module's private name.

    If this fails, promote the name and document why it is public, or test it through the
    public path that calls it. Do not add an exemption here.
    """
    offenders = [
        hit
        for root in SCANNED
        for path in sorted(Path(root).rglob("*.py"))
        for hit in private_imports(path.read_text(encoding="utf-8"), str(path))
    ]
    assert offenders == [], f"private names imported across a module boundary: {offenders}"


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("from rhiza_task.config import Config, _coerce", True),
        ("from .conftest import Recorder, _task_modules", True),
        ("from ..spec import _clauses", True),
        ("from tests.conftest import _helper", True),
        ("from rhiza_task.config import Config", False),
        ("from rhiza_task import __version__", False),
        ("from _pytest.monkeypatch import MonkeyPatch", False),
        ("from hypothesis import _private", False),
        ('"""from rhiza_task.config import _coerce"""', False),
    ],
)
def test_the_check_sees_both_spellings(source: str, caught: bool) -> None:
    """The scan above reports nothing, so show that it would have reported the real cases.

    The first two rows are the two violations this repository actually had: the absolute one
    the grep missed (#224) and the relative one it caught (#118). The last row is the reason
    for reading the AST: a docstring that quotes an import is not an import.

    Args:
        source: One line of Python.
        caught: Whether it should be reported.
    """
    assert bool(private_imports(source, "<snippet>")) is caught
