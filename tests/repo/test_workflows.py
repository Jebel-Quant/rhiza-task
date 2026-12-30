"""Rules for this repository's workflows that ``rhiza-task rhiza-test`` does not check.

pytest-rhiza's ``test_workflows`` has the general ones: pinned actions, a time limit on every
job, no tolerated failure and no outside text in a script. Here are the read-only token, the
list of required checks, and that no exception is made to those rules.

Read as text, because the test environment has no YAML parser and does not need one for this.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest

GITHUB = Path(__file__).resolve().parents[2] / ".github"
WORKFLOWS = sorted((GITHUB / "workflows").glob("*.yml"))
FILES = [*WORKFLOWS, *sorted((GITHUB / "actions").rglob("action.y*ml"))]


def code_lines(text: str) -> list[str]:
    """Drop the comments, which discuss the settings these tests look for.

    Args:
        text: The workflow.

    Returns:
        Every line that is not a comment.
    """
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def check_names(text: str) -> set[str]:
    """List the checks a workflow's jobs report, one for each cell of a matrix.

    Args:
        text: The workflow.

    Returns:
        The names as GitHub shows them.
    """
    _, _, jobs = "\n".join(code_lines(text)).partition("\njobs:\n")
    names = set()
    for body in re.split(r"^  [\w-]+:[^\n]*$", jobs, flags=re.MULTILINE)[1:]:
        name = re.search(r"^    name: (.+)$", body, re.MULTILINE)
        assert name, body
        matrix = {
            key: re.findall(r"[\w./-]+", row) for key, row in re.findall(r"^        ([\w-]+): \[(.+)\]", body, re.M)
        }
        for cell in itertools.product(*matrix.values()):
            shown = name[1]
            for key, value in zip(matrix, cell, strict=True):
                shown = shown.replace(f"${{{{ matrix.{key} }}}}", value)
            names.add(shown)
    return names


def test_every_ci_job_is_a_required_check() -> None:
    """A job that is not required can fail and the pull request still merges (#445, #455).

    ``weekly.yml`` compares the same list with the setting on GitHub.
    """
    listed = (GITHUB / "required-checks.txt").read_text(encoding="utf-8").splitlines()
    names = [line for line in listed if not line.startswith("#")]
    assert len(names) == len(set(names))
    assert set(names) == check_names((GITHUB / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "grep -v '^#' .github/required-checks.txt" in (GITHUB / "workflows" / "weekly.yml").read_text("utf-8")


def test_the_job_names_are_read_with_their_matrix() -> None:
    """One name for each cell, and a job without a matrix as it is."""
    text = "\njobs:\n  a:\n    name: a (${{ matrix.os }}, ${{ matrix.v }})\n    strategy:\n      matrix:\n"
    text += '        os: [x, y]\n        v: ["1.0"]\n  b:\n    name: b\n'
    assert check_names(text) == {"a (x, 1.0)", "a (y, 1.0)", "b"}


def test_there_are_workflows_to_check() -> None:
    """A moved folder would leave the tests below with no cases, and passing."""
    assert WORKFLOWS
    assert len(FILES) > len(WORKFLOWS)


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.parent.name + "/" + path.name)
def test_nothing_is_excepted(path: Path) -> None:
    """A tolerated failure hid a release whose package had not been downloaded (#438).

    pytest-rhiza accepts one that is worked out for each run, and any with a ``rhiza-allow`` comment.

    Args:
        path: The file to read.
    """
    text = path.read_text(encoding="utf-8")
    assert "rhiza-allow" not in text
    assert [line for line in code_lines(text) if "continue-on-error:" in line] == []


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_the_default_token_can_only_read(path: Path) -> None:
    """A job that needs to write asks for it itself, where a reader sees why.

    Args:
        path: The workflow to read.
    """
    assert re.search(r"^permissions:\n  contents: read\n(?!  \S)", path.read_text(encoding="utf-8"), re.MULTILINE)
