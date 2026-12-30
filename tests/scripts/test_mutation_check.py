"""The mutation check finds the right changes, and fails for the right reasons (#445).

Nothing here runs a suite: the process start is replaced, as everywhere under ``tests/``. What
is asserted is the part that decides, because a check that tried nothing would report success.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from .test_ci_scripts import load

ROOT = Path(__file__).resolve().parents[2]

SAMPLE = '''\
"""A module."""
FLAG = True


class Box:
    """A box."""

    def fits(self, size, limit):
        """Say so."""
        if size <= limit and not self.full:
            return f"{size == limit}"
        return (size
                in limit)


if __name__ == "__main__":  # pragma: no cover - delegation
    pass
'''


@pytest.fixture
def check() -> ModuleType:
    """Load the script.

    Returns:
        The loaded module.
    """
    return load(ROOT / ".github" / "scripts" / "mutation_check.py")


@pytest.fixture
def operators() -> ModuleType:
    """Load the module that makes the changes.

    Returns:
        The loaded module.
    """
    return load(ROOT / ".github" / "scripts" / "mutation_operators.py")


@pytest.fixture
def small(tmp_path: Path, check: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the script at a small repository.

    Args:
        tmp_path: pytest's temporary directory.
        check: The script.
        monkeypatch: pytest's patcher.

    Returns:
        The repository, with one module of two changes and an empty accepted list.
    """
    root = tmp_path / "repo"
    (root / check.SOURCE).mkdir(parents=True)
    (root / check.SOURCE / "a.py").write_text("def f(x):\n    return x == 1\n\n\ndef g(x):\n    return x > 1\n")
    accepted = root / "accepted.toml"
    accepted.write_text("accepted = []\n")
    monkeypatch.setattr(check, "ROOT", root)
    monkeypatch.setattr(check, "ACCEPTED", accepted)
    return root


def answers(monkeypatch: pytest.MonkeyPatch, noticed: str, diff: str = "") -> None:
    """Stand in for git and for the suite.

    Args:
        monkeypatch: pytest's patcher.
        noticed: Text that makes the suite fail when a module contains it.
        diff: What git prints.
    """

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Answer one command.

        Args:
            argv: The command.
            **kwargs: Read for the folder.

        Returns:
            The finished process.
        """
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0, diff, "")
        text = "".join(p.read_text() for p in Path(str(kwargs["cwd"])).rglob("a.py"))
        return subprocess.CompletedProcess(argv, int(noticed in text), "", "")

    monkeypatch.setattr(subprocess, "run", run)


def test_finds_each_kind_of_change_and_names_its_place(check: ModuleType) -> None:
    """The f-string, the expression over two lines and the excluded line are left alone.

    Args:
        check: The script.
    """
    names = [m.name for m in check.mutants("m.py", SAMPLE) if "f'" not in m.name and "size == limit" not in m.name]
    assert names == [
        "m.py::: True -> False",
        "m.py::Box.fits: size <= limit and not self.full -> size <= limit or not self.full",
        "m.py::Box.fits: size <= limit -> size < limit",
        "m.py::Box.fits: not self.full -> self.full",
    ]


def test_only_the_expression_changes(check: ModuleType) -> None:
    """The rest of the line, non-ASCII text included, stays as it was.

    Args:
        check: The script.
    """
    (mutant,) = check.mutants("m.py", 'x = "é", a is None, 1\n')
    assert mutant.text == 'x = "é", (a is not None), 1\n'


def test_a_repeated_change_is_numbered(check: ModuleType) -> None:
    """Accepting one of two equal expressions in a function does not accept the other.

    Args:
        check: The script.
    """
    names = [m.name for m in check.mutants("m.py", "a = x in y\nb = x in y\n")]
    assert names == ["m.py::: x in y -> x not in y", "m.py::: x in y -> x not in y #2"]


def test_reads_the_new_line_numbers_from_a_diff(check: ModuleType) -> None:
    """A deletion adds no line, and a hunk without a count is one line.

    Args:
        check: The script.
    """
    diff = "--- a/x.py\n+++ b/x.py\n@@ -3 +4,2 @@ def f\n+a\n+b\n@@ -9,2 +10,0 @@\n-c\n@@ -20 +18 @@\n+d\n"
    assert check.changed_lines(diff) == {("x.py", 4), ("x.py", 5), ("x.py", 18)}


def test_a_change_no_test_notices_fails(
    check: ModuleType, small: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The suite here notices the first change and not the second.

    Args:
        check: The script.
        small: The repository.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    answers(monkeypatch, noticed="!=")
    assert check.main(["--workers", "2"]) == 1
    out = capsys.readouterr().out
    assert "2 of 2 changes tried, 1 noticed by no test" in out
    assert out.count("::error::") == 1
    assert "::error::no test notices line 6: src/rhiza_task/a.py::g: x > 1 -> x >= 1" in out
    assert (small / check.SOURCE / "a.py").read_text().count("==") == 1


def test_the_accepted_list_is_kept_honest(
    check: ModuleType, small: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An accepted change passes, one a test notices fails, and so does one that is gone.

    Args:
        check: The script.
        small: The repository.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    answers(monkeypatch, noticed="!=")
    here = "src/rhiza_task/a.py"
    entry = '[[accepted]]\nchange = "{}"\nreason = "r"\n'
    check.ACCEPTED.write_text(entry.format(f"{here}::g: x > 1 -> x >= 1"))
    assert check.main([]) == 0
    check.ACCEPTED.write_text(entry.format(f"{here}::f: x == 1 -> x != 1") + entry.format(f"{here}::h: gone -> x"))
    assert check.main(["--shard", "1/2"]) == 1
    out = capsys.readouterr().out
    assert f"accepted, but a test notices it now: {here}::f: x == 1 -> x != 1" in out
    assert f"accepted, but there is no such code: {here}::h: gone -> x" in out
    assert small.is_dir()


@pytest.mark.parametrize(("diff", "tried"), [("+++ b/src/rhiza_task/a.py\n@@ -2 +2 @@\n", 1), ("", 0)])
def test_a_pull_request_tries_only_its_own_lines(
    diff: str,
    tried: int,
    check: ModuleType,
    small: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A pull request that leaves ``src/`` alone tries nothing and passes.

    Args:
        diff: What git prints.
        tried: How many changes that leaves.
        check: The script.
        small: The repository.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    answers(monkeypatch, noticed="!=", diff=diff)
    assert check.main(["--base", "origin/main"]) == 0
    assert f"{tried} of 2 changes tried" in capsys.readouterr().out
    assert small.is_dir()


def test_a_suite_that_already_fails_stops_the_check(
    check: ModuleType, small: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise every change would look noticed.

    Args:
        check: The script.
        small: The repository.
        monkeypatch: pytest's patcher.
    """
    answers(monkeypatch, noticed="def f")
    with pytest.raises(SystemExit, match="fails before anything is changed"):
        check.main([])
    assert small.is_dir()


def test_a_change_that_hangs_the_suite_is_noticed(
    check: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run is stopped after a while and counts as a failure.

    Args:
        check: The script.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """

    def hang(argv: list[str], **kwargs: object) -> None:
        """Take too long.

        Args:
            argv: The command.
            **kwargs: Read for the limit.

        Raises:
            TimeoutExpired: Always.
        """
        assert kwargs["timeout"] == check.TIMEOUT
        raise subprocess.TimeoutExpired(argv, check.TIMEOUT)

    monkeypatch.setattr(subprocess, "run", hang)
    assert check.suite_passes(tmp_path) is False


def test_every_accepted_change_exists_and_has_a_reason(check: ModuleType) -> None:
    """The weekly run would say so too, but a renamed function should not wait for it.

    Args:
        check: The script.
    """
    accepted = check.tomllib.loads(check.ACCEPTED.read_text(encoding="utf-8"))["accepted"]
    names = [entry["change"] for entry in accepted]
    assert len(names) == len(set(names))
    assert set(names) - {mutant.name for mutant in check.all_mutants(ROOT)} == set()
    assert all(len(entry["reason"].split()) > 3 for entry in accepted)


@pytest.mark.parametrize("column", [0, 5])
def test_an_expression_python_misplaces_is_left_alone(operators: ModuleType, column: int) -> None:
    """Python 3.11 gives an expression inside an f-string the wrong position.

    Args:
        operators: The module that makes the changes.
        column: Where the node claims to start: once on other code, once on no code at all.
    """
    node = ast.parse("a == b", mode="eval").body
    node.col_offset, node.end_col_offset = column, column + 4
    assert operators.spliced(["abcd == (e)\n"], node, "a != b") is None


def test_a_boolean_is_named_by_what_it_is_given_to(check: ModuleType) -> None:
    """Numbers alone would shift when a line is added above.

    Args:
        check: The script.
    """
    source = "class C:\n    a: bool = True\ndef f(x, b=True, *, y, c=False):\n    g.h(d=True)\n    return True\n"
    names = [m.name.removeprefix("m.py::") for m in check.mutants("m.py", source)]
    assert names == [
        "C: a=True -> False",
        "f: c=False -> True",
        "f: b=True -> False",
        "f: g.h d=True -> False",
        "f: True -> False",
    ]


def test_the_suite_runs_without_this_file(check: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another test here fails for each accepted change once it is made, so it would seem noticed.

    Args:
        check: The script.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """
    asked: list[str] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Remember the command.

        Args:
            argv: The command.
            **_: Not read.

        Returns:
            A finished process.
        """
        asked.extend(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert check.suite_passes(tmp_path) is True
    assert f"--ignore={Path(__file__).relative_to(ROOT).as_posix()}" in asked
