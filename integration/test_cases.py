"""Run every case in ``cases.toml`` through the real CLI, against a checked-in fixture.

Each case copies its fixture (and optional overlay) into a fresh temporary directory,
commits it to a throwaway git repository, runs ``python -m rhiza_task <task> --root <dir>``,
and then asserts four things about what happened:

- the summary row for the task carries the expected status;
- the exit code agrees with it -- zero for ``ok`` and ``skipped``, non-zero for ``failed``;
- every ``output`` substring appears, and every ``files`` pattern matches a non-empty file;
- nothing else is left behind: ``git status`` shows only what the case lists under ``leaves``.

A case with ``repeat`` runs its task twice first, because the second run meets the first
one's reports, builds and caches, and has to end the same way (#445).

The copy is what lets a fixture live in this repository at all. A ``go.mod`` or
``Cargo.toml`` at the root of *this* checkout would change which layers it resolves to, but
one under ``integration/fixtures/`` is invisible to ``detect_layers``, and the copy is where
the task runs. The commit is there because prek, behind ``fmt``, only sees tracked files.

A case whose toolchain is not on PATH skips locally and fails under ``--require-tools``,
which every CI job passes: a skip there would be a job reporting green for a layer it never
ran.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
CASES_FILE = HERE / "cases.toml"

# What a consumer ignores, which the fixtures mostly do not say themselves. This repository's
# own list stands in for it, so a new output has to be ignored here or named by its case.
IGNORED = HERE.parent / ".gitignore"

# How long one case may take. `rust:all` compiles cargo-nextest, cargo-llvm-cov, cargo-deny
# and the rest on a cold runner, which is the slowest thing here by a distance.
TIMEOUT_SECONDS = 3600


@dataclass(frozen=True)
class Case:
    """One row of ``cases.toml``.

    Attributes:
        id: The pytest id.
        task: The registry key to run, e.g. ``go:all`` or ``python:complexity``.
        fixture: A folder under ``fixtures/``, e.g. ``go/clean``.
        status: The expected summary status: ``ok``, ``failed`` or ``skipped``.
        overlay: Another folder under ``fixtures/`` copied over the fixture, for a variant
            that differs by a file or two.
        flags: Extra CLI flags, e.g. ``--strict``.
        env: Extra environment variables, e.g. ``COMPLEXITY_MAX``.
        output: Substrings that must appear in the combined output.
        files: Glob patterns, relative to the fixture root, that must each match a
            non-empty file once the task has run.
        tools: Executables the case needs on PATH.
        leaves: Paths the task may add or change that git does not ignore.
        repeat: Run the task twice, and expect the same of the second run.
    """

    id: str
    task: str
    fixture: str
    status: str
    overlay: str | None = None
    flags: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    output: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    leaves: tuple[str, ...] = ()
    repeat: bool = False

    @property
    def layer(self) -> str:
        """Return the fixture's layer, the first segment of its path.

        Returns:
            ``python``, ``go`` or ``rust``.
        """
        return self.fixture.split("/", 1)[0]


def load_cases() -> list[Case]:
    """Read ``cases.toml``.

    Returns:
        Every case, in file order.
    """
    rows = tomllib.loads(CASES_FILE.read_text(encoding="utf-8"))["case"]
    return [
        Case(
            id=row["id"],
            task=row["task"],
            fixture=row["fixture"],
            status=row["status"],
            overlay=row.get("overlay"),
            flags=tuple(row.get("flags", ())),
            env={k: str(v) for k, v in row.get("env", {}).items()},
            output=tuple(row.get("output", ())),
            files=tuple(row.get("files", ())),
            tools=tuple(row.get("tools", ())),
            leaves=tuple(row.get("leaves", ())),
            repeat=row.get("repeat", False),
        )
        for row in rows
    ]


def build(case: Case, root: Path) -> None:
    """Materialise a case's fixture at ``root`` as a committed git repository.

    Args:
        case: The case.
        root: Where to build it; must not exist yet.
    """
    shutil.copytree(FIXTURES / case.fixture, root)
    if case.overlay:
        shutil.copytree(FIXTURES / case.overlay, root, dirs_exist_ok=True)
    # Identity and signing are passed per command so a developer's global git config -- a
    # signing key that prompts, a hook path -- cannot reach into the fixture.
    git = ["git", "-c", "user.name=integration", "-c", "user.email=integration@example.invalid"]
    git += ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run([*git, *args], cwd=root, check=True)  # noqa: S603 - fixed vectors


def run(case: Case, root: Path) -> subprocess.CompletedProcess[str]:
    """Run the case's task through the real CLI.

    ``sys.executable -m rhiza_task`` rather than a ``rhiza-task`` on PATH: it is the
    interpreter this suite runs under, so the CLI is the working tree's and not whichever
    copy happens to be installed elsewhere.

    Args:
        case: The case.
        root: The built fixture.

    Returns:
        The finished process, stdout and stderr merged.
    """
    env = {**os.environ, **case.env}
    # rich wraps at the terminal width, and a pipe has none, so a long detail would split a
    # summary row across lines. UTF-8 because Windows' default code page cannot encode
    # everything the tools print.
    env |= {"COLUMNS": "400", "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(  # noqa: S603 - the interpreter running this suite, fixed arguments
        [sys.executable, "-m", "rhiza_task", case.task, *case.flags, "--root", str(root)],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
    )


def leftovers(root: Path) -> set[str]:
    """List what differs from the committed fixture, apart from ignored files.

    Args:
        root: The fixture, after its task has run.

    Returns:
        Paths relative to ``root``, untracked, changed and deleted alike.
    """
    vector = ["git", "-c", f"core.excludesFile={IGNORED}", "status", "--porcelain", "-z", "--untracked-files=all"]
    listed = subprocess.run(  # noqa: S603 - a fixed vector
        vector, cwd=root, stdout=subprocess.PIPE, encoding="utf-8", check=True
    )
    return {entry[3:] for entry in listed.stdout.split("\0") if entry}


def summary_status(output: str, task: str) -> str | None:
    """Return the status on a task's summary row, as the CLI prints it.

    The row names the task without its layer -- ``complexity``, not ``go:complexity`` --
    and the *last* such row wins, since the summary follows the task's own output.

    Args:
        output: The CLI's combined output.
        task: The registry key the case ran.

    Returns:
        The status word, or None when no row names the task.
    """
    name = task.rpartition(":")[2]
    rows = re.findall(rf"^\s*(ok|skipped|failed|blocked)  {re.escape(name)}(?:  |$)", output, re.MULTILINE)
    return rows[-1] if rows else None


CASES = load_cases()


@pytest.mark.parametrize(
    "case",
    [pytest.param(case, id=case.id, marks=getattr(pytest.mark, case.layer)) for case in CASES],
)
def test_case(case: Case, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Run one case and check its status, exit code, output and files.

    Args:
        case: The case.
        tmp_path: Where the fixture is built.
        request: For the ``--require-tools`` option.
    """
    missing = [tool for tool in ("git", *case.tools) if shutil.which(tool) is None]
    if missing:
        message = f"not on PATH: {', '.join(missing)}"
        if request.config.getoption("--require-tools"):
            pytest.fail(f"{message} (--require-tools)")
        pytest.skip(message)

    root = tmp_path / "project"
    build(case, root)
    if case.repeat:
        first = run(case, root)
        assert summary_status(first.stdout, case.task) == case.status, f"first run\n{first.stdout}"
    result = run(case, root)
    shown = f"\n--- output of {case.task} ---\n{result.stdout}"

    assert summary_status(result.stdout, case.task) == case.status, shown
    if case.status == "failed":
        assert result.returncode != 0, shown
    else:
        assert result.returncode == 0, shown
    for text in case.output:
        assert text in result.stdout, f"{text!r} not in output{shown}"
    for pattern in case.files:
        found = [path for path in root.glob(pattern) if path.is_file() and path.stat().st_size > 0]
        assert found, f"no non-empty file matches {pattern!r}{shown}"
    unexpected = leftovers(root) - set(case.leaves)
    assert not unexpected, f"left behind {sorted(unexpected)}{shown}"
