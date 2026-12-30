"""The docs name the tasks, settings, defaults and modules the code really has.

``docs-examples`` asks whether an example parses and ``links`` whether a file exists. Neither
compares a page with the package, so a renamed task or a changed default left the page reading
perfectly and wrong, and each one was found by a person reading it (#443). These tests make
the comparison.
"""

from __future__ import annotations

import re
import textwrap
import tomllib
import unicodedata
from dataclasses import MISSING, fields
from pathlib import Path

import pytest

from rhiza_task.cli import app
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import REGISTRY

ROOT = Path(__file__).resolve().parents[2]
DOCS = sorted((ROOT / "docs").glob("*.md"))
PAGES = [*DOCS, ROOT / "README.md", ROOT / "CONTRIBUTING.md"]

FENCE = re.compile(r"^([ ]*)```(\w*)[^\n]*\n(.*?)^\1```", re.MULTILINE | re.DOTALL)
"""A fenced block: its indent, its language and its body."""

SUBCOMMANDS = {command.name for command in app.registered_commands}
"""The words after ``rhiza-task`` that are not task names."""

DESCRIBED_DEFAULTS = {"docker_image", "pytest_rhiza", "layers", "rhiza_checks", "root"}
"""Settings whose default column holds a description, because the value is derived or long."""


def page_id(path: Path) -> str:
    """Name a page in a test id.

    Args:
        path: The page.

    Returns:
        Its file name.
    """
    return path.name


def commands(text: str) -> list[str]:
    """List every task a page tells the reader to run.

    Only code is read, fences and inline spans, because prose such as "rhiza-task is" would
    otherwise look like a command.

    Args:
        text: The page.

    Returns:
        The names given to ``rhiza-task`` or to ``rhiza-task run``, without subcommands.
    """
    lines = [line.split("#")[0] for match in FENCE.finditer(text) for line in match[3].splitlines()]
    spans = [" ".join(span.split()) for span in re.findall(r"`([^`]+)`", FENCE.sub("", text))]
    found = []
    for code in [*lines, *spans]:
        for match in re.finditer(r"rhiza-task(?:@[\d.]+)?((?: +[a-z][a-z0-9:-]*(?![\w=]))+)", code):
            words = match[1].split()
            if words[0] == "run":
                found += words[1:]
            elif words[0] not in SUBCOMMANDS:
                found += words
    return found


def anchors(text: str) -> set[str]:
    """List the heading anchors the site gives a page.

    Args:
        text: The page.

    Returns:
        One slug per heading, made by Python-Markdown's rule.
    """
    slugs = set()
    for heading in re.findall(r"^#{1,6} +(.+?)\s*$", FENCE.sub("", text), flags=re.MULTILINE):
        plain = unicodedata.normalize("NFKD", heading).encode("ascii", "ignore").decode()
        slugs.add(re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", plain).strip().lower()))
    return slugs


def shown(value: object) -> str:
    """Write a default the way ``docs/configuration.md`` does.

    Args:
        value: The field's default.

    Returns:
        The text expected between the backticks.
    """
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, tuple):
        inner = ", ".join(f'"{item}"' for item in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    return '""' if value == "" else str(value)


def prose() -> dict[str, str]:
    """Read everything that describes the package.

    Returns:
        The text of each page, module, workflow and note, by path.
    """
    files = [*PAGES, *(ROOT / name for name in ("CLAUDE.md", "SECURITY.md", "docs/paper/paper.tex"))]
    files += [*(ROOT / "src").rglob("*.py"), *(ROOT / ".github").rglob("*.yml")]
    return {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in files}


def test_a_quoted_minimum_is_the_declared_one() -> None:
    """Raising typer's minimum left the old one in a comment and a docstring (#440, #456)."""
    manifest = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = dict(re.findall(r"^([\w.-]+)>=([\d.]+)", "\n".join(manifest["project"]["dependencies"]), re.MULTILINE))
    quoted = {
        (path, name, version)
        for path, text in prose().items()
        for name, version in re.findall(r"\b([\w-]+) ?>= ?(\d+(?:\.\d+)*)", text)
        if name in declared
    }
    assert any(name == "typer" for _, name, _ in quoted), "the scan no longer sees them"
    assert {quote for quote in quoted if quote[2] != declared[quote[1]]} == set()


def test_the_number_of_outcomes_is_right() -> None:
    """``blocked`` was the fourth, and three places went on saying three (#456, #464)."""
    words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    counted = {
        (path, number.lower())
        for path, text in prose().items()
        if not path.endswith("fences.py")  # it counts the outcomes of its own checker
        for number in re.findall(rf"\b({'|'.join(words)}) outcomes\b", text, re.IGNORECASE)
    }
    assert ("README.md", "four") in counted, "the scan no longer sees them"
    assert {found for found in counted if words[found[1]] != len(Status)} == set()


def test_the_api_page_lists_every_task_module() -> None:
    """Four registered modules were missing from a list that reads as complete (#443)."""
    manifest = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    registered = set(manifest["project"]["entry-points"]["rhiza_task.tasks"].values())
    listed = set(re.findall(r"^::: (\S+)", (ROOT / "docs" / "api.md").read_text(encoding="utf-8"), re.MULTILINE))
    assert registered - listed == set()


def test_the_task_page_describes_every_task() -> None:
    """A task that ships without a word on ``docs/tasks.md`` fails, and is named."""
    text = (ROOT / "docs" / "tasks.md").read_text(encoding="utf-8")
    assert sorted({s.name for s in REGISTRY.values() if not s.hidden and f"`{s.name}`" not in text}) == []


@pytest.mark.parametrize("page", PAGES, ids=page_id)
def test_every_command_names_a_real_task(page: Path) -> None:
    """A renamed or removed task fails on every page that still tells someone to run it.

    Args:
        page: The page to read.
    """
    known = set(REGISTRY) | {spec.name for spec in REGISTRY.values()}
    assert [name for name in commands(page.read_text(encoding="utf-8")) if name not in known] == []


def test_the_settings_page_gives_every_setting_its_real_default() -> None:
    """``ty_version`` moves with every bump of the pin, and its row has to move with it."""
    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    rows = dict(re.findall(r"^\| `(\w+)` \| (.+?) \| ", text, flags=re.MULTILINE))
    declared = {f.name: f.default for f in fields(Config)}
    assert set(declared) - set(rows) == set(), "settings with no row"
    assert set(rows) - set(declared) == set(), "rows for settings that do not exist"
    wrong = {
        name: (rows[name], shown(default))
        for name, default in declared.items()
        if name not in DESCRIBED_DEFAULTS and (default is MISSING or rows[name] != f"`{shown(default)}`")
    }
    assert wrong == {}, "documented default, then the real one"


@pytest.mark.parametrize("page", PAGES, ids=page_id)
def test_every_settings_example_loads(page: Path, tmp_path: Path) -> None:
    """An example with a setting that was renamed, or a value now refused, fails here.

    Args:
        page: The page to read.
        tmp_path: Where each example is written as a manifest.
    """
    for match in FENCE.finditer(page.read_text(encoding="utf-8")):
        if match[2] == "toml" and "[tool.rhiza-task]" in match[3]:
            (tmp_path / "pyproject.toml").write_text(textwrap.dedent(match[3]), encoding="utf-8")
            Config.load(root=tmp_path)


@pytest.mark.parametrize("page", DOCS, ids=page_id)
def test_every_link_to_a_heading_finds_it(page: Path) -> None:
    """The anchor is the one the site gives; pytest-rhiza's ``test_docs`` also accepts GitHub's.

    Args:
        page: The page to read.
    """
    text = page.read_text(encoding="utf-8")
    broken = [
        f"{target}#{anchor}"
        for target, anchor in re.findall(r"\]\(([\w-]+\.md)?#([^)\s]+)\)", text)
        if anchor not in anchors((page.parent / target).read_text(encoding="utf-8") if target else text)
    ]
    assert broken == []


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("```bash\nuvx rhiza-task@1.2.3 fmt test  # then deps\n```\n", ["fmt", "test"]),
        ("    ```bash\n    rhiza-task run rust:test --strict\n    ```\n", ["rust:test"]),
        ("Run `rhiza-task\ndocs-examples` first.", ["docs-examples"]),
        ("`rhiza-task print source_folder` and `rhiza-task <task>`", []),
        ("rhiza-task is a command", []),
    ],
)
def test_the_command_reader_sees_each_spelling(text: str, found: list[str]) -> None:
    """The page tests pass on an empty list, so show that the reader does find commands.

    Args:
        text: A piece of a page.
        found: The task names in it.
    """
    assert commands(text) == found


def documented_tasks() -> dict[str, set[str]]:
    """Read the ``section | tasks`` table out of the README.

    Returns:
        The backticked task names in each row, by the section the row is for.
    """
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    table = text.split("| section | tasks |", 1)[1].split("\n\n", 1)[0]
    rows = re.findall(r"^\| ([^|`]+) \| (.+) \|$", table, flags=re.MULTILINE)
    return {section: set(re.findall(r"`([^`]+)`", tasks)) for section, tasks in rows}


@pytest.mark.usefixtures("registered")
def test_every_task_is_in_its_sections_readme_row() -> None:
    """A registered, non-hidden task missing from its section's row fails, and is named.

    Row by row, because one name can belong to several sections: ``complexity`` was in the Quality
    row and missing from Rust's and Go's, which a search of the page would have passed (#290).
    """
    documented = documented_tasks()
    missing = sorted(
        f"{spec.section}: {spec.name}"
        for spec in REGISTRY.values()
        if not spec.hidden and spec.name not in documented.get(spec.section, set())
    )
    assert not missing, f"README.md's task table is missing {missing}"
