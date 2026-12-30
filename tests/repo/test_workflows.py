"""Rules for every workflow and composite action, which actionlint does not check.

Each one is a mistake that leaves the run green: a step allowed to fail, an action that can
change under its tag, a token with more rights than the job needs, or text from a pull request
or a tag pasted into a shell script. The release workflow runs only on a release, so nothing
else would report them before then.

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

OUTSIDE_TEXT = re.compile(r"\$\{\{[^}]*\b(github\.(event\b|head_ref|ref\b|ref_name)|inputs\.|secrets\b)")
"""An expression whose text is set outside the workflow. It belongs in ``env:``.

A secret counts although only an admin can set it: a ``$`` or a quote in its value would still
be read by the shell (#466).
"""


def code_lines(text: str) -> list[str]:
    """Drop the comments, which discuss the settings these tests look for.

    Args:
        text: The workflow.

    Returns:
        Every line that is not a comment.
    """
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def script_lines(text: str) -> list[str]:
    """List the lines of every ``run:`` script.

    Args:
        text: The workflow.

    Returns:
        The ``run:`` lines and everything indented below them.
    """
    found, indent = [], None
    for line in code_lines(text):
        if match := re.match(r"(\s*(?:- )?)run:", line):
            indent = len(match[1])
        elif indent is not None and line.strip() and len(line) - len(line.lstrip()) <= indent:
            indent = None
        if indent is not None:
            found.append(line)
    return found


def jobs_without_a_timeout(text: str) -> list[str]:
    """List the jobs that run steps and set no time limit of their own.

    A limit on a single step does not count, because the other steps can still hang. A job
    that calls another workflow has no steps, and GitHub does not accept a limit there.

    Args:
        text: The workflow.

    Returns:
        The names of those jobs.
    """
    _, _, jobs = "\n".join(code_lines(text)).partition("\njobs:\n")
    _, *parts = re.split(r"^  ([\w-]+):[^\n]*$", jobs, flags=re.MULTILINE)
    return [
        name
        for name, body in zip(parts[::2], parts[1::2], strict=True)
        if re.search(r"^    steps:", body, re.MULTILINE)
        and not re.search(r"^    timeout-minutes: *\d+", body, re.MULTILINE)
    ]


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
class TestEveryWorkflow:
    """One case per file, so a failure names the file."""

    def test_no_step_may_fail_unnoticed(self, path: Path) -> None:
        """A tolerated failure hid a release whose package had not been downloaded (#438).

        Args:
            path: The file to read.
        """
        assert [line for line in code_lines(path.read_text(encoding="utf-8")) if "continue-on-error:" in line] == []

    def test_every_action_is_pinned_to_a_commit(self, path: Path) -> None:
        """A tag can be moved to other code, and a commit cannot.

        Args:
            path: The file to read.
        """
        uses = re.findall(r"^\s*(?:- )?uses: *(\S+)", path.read_text(encoding="utf-8"), re.MULTILINE)
        assert [ref for ref in uses if not ref.startswith("./") and not re.search(r"@[0-9a-f]{40}$", ref)] == []

    def test_no_script_contains_text_from_outside(self, path: Path) -> None:
        """A tag name pasted into a script runs as part of it, so it goes through ``env:`` (#436).

        Args:
            path: The file to read.
        """
        assert [line for line in script_lines(path.read_text(encoding="utf-8")) if OUTSIDE_TEXT.search(line)] == []


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_the_default_token_can_only_read(path: Path) -> None:
    """A job that needs to write asks for it itself, where a reader sees why.

    Args:
        path: The workflow to read.
    """
    assert re.search(r"^permissions:\n  contents: read\n(?!  \S)", path.read_text(encoding="utf-8"), re.MULTILINE)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_job_has_a_timeout(path: Path) -> None:
    """A job that hangs is otherwise stopped only after GitHub's six hours (#457).

    Args:
        path: The workflow to read.
    """
    assert jobs_without_a_timeout(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("job", "caught"),
    [
        ("    runs-on: ubuntu-latest\n    steps:\n      - run: echo", True),
        ("    steps:\n      - run: echo\n        timeout-minutes: 5", True),
        ("    # timeout-minutes: 5\n    steps:\n      - run: echo", True),
        ("    timeout-minutes: 5\n    steps:\n      - run: echo", False),
        ("    uses: ./.github/workflows/other.yml", False),
    ],
)
def test_the_job_reader_finds_a_missing_timeout(job: str, caught: bool) -> None:
    """The test above finds nothing, so show that it would have, beside a job that has one.

    Args:
        job: The body of a job.
        caught: Whether it should be reported.
    """
    text = f"on: push\njobs:\n  first:\n    timeout-minutes: 5\n    steps:\n      - run: echo\n  second:\n{job}\n"
    assert jobs_without_a_timeout(text) == (["second"] if caught else [])


@pytest.mark.parametrize(
    ("script", "caught"),
    [
        ('      - run: echo "${{ github.event.release.tag_name }}"', True),
        ("        run: |\n          echo ${{ github.head_ref }}", True),
        ("        run: |\n          echo ${{ inputs.name }}", True),
        ('        run: |\n          export TOKEN="${{ secrets.TOKEN }}"', True),
        ("        run: pytest --python ${{ matrix.python }}", False),
        ("        run: echo\n        env:\n          TAG: ${{ github.ref_name }}", False),
        ("        env:\n          TOKEN: ${{ secrets.TOKEN }}\n        run: echo", False),
        ("        # run: echo ${{ github.head_ref }}", False),
    ],
)
def test_the_script_reader_finds_outside_text(script: str, caught: bool) -> None:
    """The scan above finds nothing, so show that it would have.

    Args:
        script: A piece of a workflow.
        caught: Whether it should be reported.
    """
    assert any(OUTSIDE_TEXT.search(line) for line in script_lines(script)) is caught
