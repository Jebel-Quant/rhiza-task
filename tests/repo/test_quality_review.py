"""What a quality review looks for by reading, as far as a program can answer it.

``/rhiza:quality`` runs the gates, reads the design and then scores both. The gates run in CI
already, and most of the reading has its own test module: ``test_layering``, ``test_safeguards``,
``test_workflows``, ``test_docs_match_code``, ``test_every_task`` and ``test_broken_settings``.
Here is the rest of it, by the review's own headings. What stays with a reader is whether an
explanation is right and whether a design is good.

**A limit here is a decision, not a measurement.** When one is reached, split the code or drop
the claim. Raising it is possible too, in the same commit and with the reason.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
import typer

from rhiza_task import cli
from rhiza_task.config import Config
from rhiza_task.spec import REGISTRY

from ..conftest import task_modules

ROOT = Path(__file__).resolve().parents[2]
SOURCES = sorted((ROOT / "src").rglob("*.py"))
SCRIPTS = sorted((ROOT / ".github" / "scripts").glob("*.py"))
TESTS = sorted((ROOT / "tests").rglob("*.py"))
WORKFLOWS = sorted((ROOT / ".github").rglob("*.yml"))
PAGES = [*sorted((ROOT / "docs").glob("*.md")), *(ROOT / f"{name}.md" for name in ("README", "CLAUDE", "CONTRIBUTING"))]

FUNCTION_LINES = 40
"""The most lines of code in one function, without its docstring, comments and blank lines."""

MODULE_STATEMENTS = 250
"""The most statements in one module. Not lines: comments are wanted here, and count as lines."""

CLAIMS = 84
"""The most claims about the rest of the repository in ``src/`` and ``.github/``. Lower it freely."""

CLAIM = re.compile(
    r"\b(the only|only one|nothing else|nowhere|no other|the one (case|caller|recipe|place|task|gate))\b", re.I
)

PACKAGE_MODULES = [
    ".".join(path.relative_to(ROOT / "src").with_suffix("").parts) for path in SOURCES if path.stem[0] != "_"
]
PUBLIC_MODULES = ("spec", "uv", "config", "runner", "cli")
PUBLIC_API = Path(__file__).with_name("public_api.txt")

ELSEWHERE = {
    ".github/actions/release-publish/action.yml",  # the template's
    "tests/docs/test_doc_consistency.py",  # rhiza's own
}
"""Files that comments name and that belong to another repository."""


def relative(path: Path) -> str:
    """Name a file the way a person would.

    Args:
        path: A file of this repository.

    Returns:
        Its path from the root, with forward slashes on every system.
    """
    return path.relative_to(ROOT).as_posix()


def functions(tree: ast.AST) -> Iterator[ast.FunctionDef]:
    """Find every function and method.

    Args:
        tree: A parsed module.

    Yields:
        One node for each, nested ones included.
    """
    yield from (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))


def code_lines(source: str) -> dict[str, int]:
    """Measure the functions of a module.

    Args:
        source: The module's text.

    Returns:
        The lines of code of each function, by name.
    """
    lines = source.splitlines()
    sizes = {}
    for node in functions(ast.parse(source)):
        body = node.body[1:] if ast.get_docstring(node) else node.body
        kept = lines[body[0].lineno - 1 : node.end_lineno] if body else []
        sizes[node.name] = sum(1 for line in kept if line.strip() and not line.strip().startswith("#"))
    return sizes


def unhandled_starts(source: str) -> list[int]:
    """Find where a program is started and the system's refusal is not handled.

    Args:
        source: The module's text.

    Returns:
        The line of each ``subprocess`` call that is not in a ``try`` with an ``OSError`` handler.
    """
    tree = ast.parse(source)
    handled: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(h.type and "OSError" in ast.unparse(h.type) for h in node.handlers):
            handled |= {child for statement in node.body for child in ast.walk(statement)}
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("subprocess.") and node not in handled
    ]


def public_names(name: str) -> Iterator[str]:
    """List what a consumer can use of one documented module.

    Args:
        name: The module, without the package.

    Yields:
        One entry for each public name it defines, and for each parameter or attribute of one.
    """
    for node in ast.parse((ROOT / "src" / "rhiza_task" / f"{name}.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            yield from (f"{name}.{t.id}" for t in targets if isinstance(t, ast.Name) and t.id[0] != "_")
        if isinstance(node, ast.FunctionDef) and node.name[0] != "_":
            yield f"{name}.{node.name}()"
            args = node.args
            named = [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, (args.vararg, args.kwarg))]
            yield from (f"{name}.{node.name}({arg.arg})" for arg in named)
        if isinstance(node, ast.ClassDef) and node.name[0] != "_":
            yield f"{name}.{node.name}"
            for member in node.body:
                assigned = member.targets if isinstance(member, ast.Assign) else [getattr(member, "target", None)]
                labels = [getattr(member, "name", ""), *(t.id for t in assigned if isinstance(t, ast.Name))]
                yield from (f"{name}.{node.name}.{label}" for label in labels if label and label[0] != "_")


def public_api() -> set[str]:
    """List everything a consumer can rely on, as CLAUDE.md defines it.

    Returns:
        The tasks, the commands with their options, the settings and the documented modules' names.
    """
    for module in task_modules():
        importlib.import_module(module.__name__)
    commands = typer.main.get_command(cli.app).commands  # type: ignore[attr-defined]
    found = {f"task {key}" for key, spec in REGISTRY.items() if not spec.hidden}
    found |= {f"command {name}" for name in commands}
    found |= {f"command {n} {opt}" for n, c in commands.items() for p in c.params for opt in p.opts if opt[0] == "-"}
    found |= {f"setting {field.name}" for field in dataclasses.fields(Config)}
    return found.union(*(public_names(name) for name in PUBLIC_MODULES))


# --- complexity and responsibility ---------------------------------------------------------


@pytest.mark.parametrize("path", [*SOURCES, *SCRIPTS], ids=relative)
def test_no_function_or_module_grows_too_large(path: Path) -> None:
    """``complexity`` counts branches, so a long function without any passes it.

    Args:
        path: A module.
    """
    source = path.read_text(encoding="utf-8")
    assert {name: size for name, size in code_lines(source).items() if size > FUNCTION_LINES} == {}
    assert sum(isinstance(node, ast.stmt) for node in ast.walk(ast.parse(source))) <= MODULE_STATEMENTS


def test_only_code_counts_as_length() -> None:
    """Explaining a function must not bring it closer to the limit."""
    assert code_lines('def f():\n    """Doc.\n\n    More.\n    """\n    # why\n\n    a = 1\n    return a\n') == {"f": 2}


# --- error handling -------------------------------------------------------------------------


@pytest.mark.parametrize("path", SOURCES, ids=relative)
def test_every_program_start_handles_a_refusal(path: Path) -> None:
    """A file that is there and cannot be run ended in a traceback, in five places (#491).

    Args:
        path: A module.
    """
    assert unhandled_starts(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("subprocess.run(a)", [1]),
        ("try:\n    subprocess.run(a)\nexcept FileNotFoundError:\n    pass", [2]),
        ("try:\n    pass\nexcept OSError:\n    subprocess.call(a)", [4]),
        ("try:\n    x = subprocess.run(a).stdout\nexcept OSError:\n    pass", []),
    ],
)
def test_an_unhandled_start_is_seen(source: str, found: list[int]) -> None:
    """The scan above finds nothing, so show that it would have.

    Args:
        source: A few lines of Python.
        found: The lines to report.
    """
    assert unhandled_starts(source) == found


def test_a_missing_tool_is_reported_with_where_to_get_it() -> None:
    """A guard writes its own message, which names the tool and not how to install it."""
    for module in task_modules():
        importlib.import_module(module.__name__)
    assert [
        key for key, spec in REGISTRY.items() for guard in spec.guards if guard.tool and "http" not in guard.reason
    ] == []


# --- public API -----------------------------------------------------------------------------


def test_the_public_api_is_the_recorded_one() -> None:
    """Removing or renaming any of it breaks a consumer, and no gate would say so.

    ``gone`` is a breaking change: ``feat!:`` and a major version. ``new`` is a promise from now
    on. Either way, edit ``tests/repo/public_api.txt`` in the same commit.
    """
    recorded, actual = set(PUBLIC_API.read_text(encoding="utf-8").splitlines()), public_api()
    assert {"gone": sorted(recorded - actual), "new": sorted(actual - recorded)} == {"gone": [], "new": []}


def test_the_supported_pythons_are_named_alike() -> None:
    """The oldest one is in the manifest twice, and in the file that picks the local one."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    oldest = re.findall(r"Python :: (3\.\d+)", "\n".join(project["classifiers"]))[0]
    assert re.match(r">=(3\.\d+)", project["requires-python"])[1] == oldest  # type: ignore[index]
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() == oldest


# --- documentation --------------------------------------------------------------------------


def test_the_site_menu_and_the_pages_match() -> None:
    """A page that is not in the menu is built, and nobody finds it."""
    menu = (ROOT / "mkdocs.yml").read_text(encoding="utf-8").partition("\nnav:")[2].partition("\nextra:")[0]
    assert set(re.findall(r": ([\w/]+\.md)$", menu, re.M)) == {page.name for page in (ROOT / "docs").glob("*.md")}


def test_the_ci_jobs_are_described() -> None:
    """CLAUDE.md lists the jobs and says that its list is the enumeration."""
    jobs = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8").partition("\njobs:")[2]
    described = (ROOT / "CLAUDE.md").read_text(encoding="utf-8").partition("## Where the gates run")[2]
    names = re.findall(r"^  ([\w-]+):$", jobs, re.M)
    assert names
    assert [name for name in names if f"**`{name}`**" not in described] == []


@pytest.mark.parametrize("path", [*SOURCES, *SCRIPTS, *WORKFLOWS, *PAGES], ids=relative)
def test_every_file_named_in_prose_exists(path: Path) -> None:
    """A file that moved leaves its old name behind in comments and pages.

    ``ci.yml`` also writes a few files into a scratch project, and those are left out.

    Args:
        path: The file that names others.
    """
    named = set(
        re.findall(
            r"(?<![\w/.:-])((?:src/rhiza_task|tests|integration|\.github)/[\w./-]*\w\.(?:py|yml|toml|md|txt))",
            path.read_text(encoding="utf-8"),
        )
    )
    scratch = {"tests/benchmarks/test_bench.py", "tests/stress/test_load.py", "tests/test_props.py"}
    known = ELSEWHERE | (scratch if path.name == "ci.yml" else set())
    assert sorted(name for name in named - known if not (ROOT / name).exists()) == []


@pytest.mark.parametrize("path", [*SOURCES, *TESTS], ids=relative)
def test_every_reference_to_this_package_resolves(path: Path) -> None:
    """The API page turns these into links, and a renamed target leaves plain text.

    Args:
        path: The module whose docstrings are read.
    """
    for module in PACKAGE_MODULES:
        importlib.import_module(module)
    missing = []
    for target in sorted(set(re.findall(r":\w+:`~?(rhiza_task[\w.]*)`", path.read_text(encoding="utf-8")))):
        found: object = importlib.import_module("rhiza_task")
        for part in target.split(".")[1:]:
            if not hasattr(found, part) and part not in getattr(found, "__dataclass_fields__", {}):
                missing.append(target)
                break
            found = getattr(found, part, None)
    assert missing == []


def test_comments_make_no_more_claims_about_other_code() -> None:
    """A claim to be the only one is true until somebody adds a second one elsewhere (#492).

    A program cannot tell a true claim from a false one, so this holds their number. If it
    fails, say what the code does and leave out how it compares with the rest.
    """
    found = {relative(p): len(CLAIM.findall(p.read_text(encoding="utf-8"))) for p in [*SOURCES, *SCRIPTS, *WORKFLOWS]}
    assert sum(found.values()) <= CLAIMS, sorted(found.items(), key=lambda item: -item[1])[:8]


# --- tests ----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", TESTS, ids=relative)
def test_no_test_is_switched_off(path: Path) -> None:
    """A test marked to be skipped or to fail stays green whatever happens to the code.

    Calling ``pytest.skip`` from inside a test is fine: there a condition decides.

    Args:
        path: A test module.
    """
    marks = [
        ast.unparse(d) for node in functions(ast.parse(path.read_text(encoding="utf-8"))) for d in node.decorator_list
    ]
    assert [mark for mark in marks if re.match(r"pytest\.mark\.(skip\b|xfail)", mark)] == []
