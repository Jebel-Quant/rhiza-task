"""Edges that full coverage did not reach (#436).

Every line below was already executed by another test, and could still be changed without one
failing: a comparison at its boundary, a folder that exists already, a message nobody read.
Mutating ``src/`` one operator at a time is what found them.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

import rhiza_task
from rhiza_task import cli
from rhiza_task import uv as uv_module
from rhiza_task.config import Config
from rhiza_task.spec import Skip
from rhiza_task.tasks import (
    book,
    dist,
    doctor,
    extras,
    fences,
    go,
    nav,
    python,
    quality,
    release,
    rust,
    setup,
    template,
)

from ..conftest import Recorder

GO_TASKS = (go.test, go.coverage)
RUST_TASKS = (rust.test, rust.coverage, rust.complexity)
PYTHON_TASKS = (
    python.coverage,
    python.test_minimal,
    python.audit,
    python.complexity,
    extras.benchmark,
    extras.hypothesis_test,
    extras.stress,
)


@pytest.mark.parametrize("body", [*GO_TASKS, *RUST_TASKS, *PYTHON_TASKS], ids=lambda f: f"{f.__module__}.{f.__name__}")
def test_a_task_runs_with_and_without_its_report_folder(
    body: Callable[[Config], object], cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first run creates the folder under ``_tests``, and the second finds it there.

    Args:
        body: The task.
        cfg: The resolved config, of a tree with no ``_tests``.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setattr(go, "_cobertura", lambda *_: None)
    monkeypatch.setattr(go, "_total_coverage", lambda _: 100.0)
    monkeypatch.setattr(rust, "_has_doctests", lambda _: False)
    calls = []
    for _ in range(2):
        try:
            body(cfg)
        except Skip as skip:
            assert "radon wrote no report" in str(skip)  # noqa: PT017 - the recorder writes none
        calls.append(len(recorder.calls))
    assert calls[1] == 2 * calls[0] > 0


def test_go_coverage_exactly_at_the_floor_passes(
    cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The floor is the lowest passing figure, so 100% passes a floor of 100.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(go, "_cobertura", lambda *_: None)
    monkeypatch.setattr(go, "_total_coverage", lambda _: float(cfg.coverage_fail_under))
    go.coverage(cfg)
    assert f"(floor: {cfg.coverage_fail_under}%)" in capsys.readouterr().out.splitlines()[-1]


@pytest.mark.parametrize(
    ("status", "warned"),
    [(0, False), (3, True)],
)
def test_a_failed_badge_is_reported_and_the_book_kept(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int, warned: bool
) -> None:
    """The badge is not worth failing a book for, but its absence is worth a line.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
        status: What genbadge exits with.
        warned: Whether a warning is expected.
    """
    (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
    (cfg.root / "_tests").mkdir()
    (cfg.root / "_tests" / "coverage.xml").write_text("<coverage/>")

    def fake_uvx(name: str, *_args: str, **kwargs: object) -> int:
        """Build a one-page site, or fail as genbadge.

        Args:
            name: The tool.
            *_args: Its arguments.
            **kwargs: The keyword arguments.

        Returns:
            The exit status.
        """
        if name.startswith("genbadge"):
            assert kwargs["check"] is False
            return status
        cfg.path("book_output").mkdir()
        (cfg.path("book_output") / "index.html").write_text("home")
        return 0

    monkeypatch.setattr(book, "uvx", fake_uvx)
    book.book(cfg)
    out = capsys.readouterr().out
    assert ("genbadge exited 3; the book has no coverage badge" in out) is warned
    assert "[SUCCESS]" in out


def test_nav_survives_blank_lines_and_unindented_comments() -> None:
    """Neither ends the ``nav:`` block, so the pages after them are still checked."""
    assert nav._nav_targets("nav:\n  - a.md\n\n# later\n  - b.md\n") == ["a.md", "b.md"]


def test_only_text_reports_are_scrubbed(tmp_path: Path) -> None:
    """A file with another suffix is left alone, even when it holds the path.

    Args:
        tmp_path: The repository root and the published copy.
    """
    for name in ("page.html", "data.bin"):
        (tmp_path / name).write_text(f"{tmp_path}/src")
    book._scrub_local_paths(tmp_path, tmp_path)
    assert (tmp_path / "page.html").read_text() == "./src"
    assert (tmp_path / "data.bin").read_text() == f"{tmp_path}/src"


@pytest.mark.parametrize(
    ("declaration", "problems"),
    [('{file = "COPYING"}', 1), ('{text = "see the file"}', 0), ('"LicenseRef-file"', 0)],
)
def test_only_the_file_form_of_license_names_a_file(tmp_path: Path, declaration: str, problems: int) -> None:
    """A licence given as text or as an expression declares no file to look for.

    Args:
        tmp_path: The project root, without any licence file.
        declaration: The value of ``license``.
        problems: How many problems are expected.
    """
    (tmp_path / "pyproject.toml").write_text(f"[project]\nlicense = {declaration}\n")
    assert len(dist.declared_license_files(tmp_path)[1]) == problems


@pytest.mark.parametrize(("length", "valid"), [(253, True), (254, False)])
def test_a_host_name_may_have_253_characters(length: int, valid: bool) -> None:
    """The limit DNS sets, on both sides of it.

    Args:
        length: The length of the name.
        valid: Whether it is accepted.
    """
    host = ".".join(["a" * 49] * 6)[: length - 4] + ".com"
    assert len(host) == length
    assert release._valid_hostname(host) is valid
    assert release.valid_endpoint(f"https://{host}/") is valid


def test_the_hook_path_has_a_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside a repository git answers nothing, and the usual place is assumed.

    Args:
        tmp_path: The root.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setattr(quality, "_git", lambda *_a, **_k: "")
    assert quality._hook_path(tmp_path, "git") == tmp_path / ".git" / "hooks" / "pre-commit"


@pytest.mark.parametrize(("bash", "yaml_ran"), [("/bin/bash", True), (None, False)])
def test_unchecked_fences_are_reported_only_when_there_are_some(
    capsys: pytest.CaptureFixture[str], bash: str | None, yaml_ran: bool
) -> None:
    """A line about a missing tool is for fences that needed it.

    Args:
        capsys: pytest's output capture.
        bash: The bash found.
        yaml_ran: Whether the yaml parser ran.
    """
    shell, yaml = (fences.Fence("a.md", 1, language, "x") for language in ("bash", "yaml"))
    fences._report([fences.Fence("a.md", 1, "python", "x")], None, False, 1)
    assert "unchecked" not in capsys.readouterr().out
    fences._report([shell, yaml], bash, yaml_ran, 1)
    assert capsys.readouterr().out.count("went unchecked") == (0 if bash else 2)


def test_doctor_marks_every_kind_of_miss(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing, outdated and unreadable are each a ``[FAIL]``, in the line as in the verdict.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(doctor, "TOOLS", tuple(doctor.Tool(n, "2.0", "https://x") for n in ("none", "old", "odd")))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None if name == "none" else name)
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout="1.0" if argv[0] == "old" else "?"),
    )
    with pytest.raises(doctor.Failed, match="none, old, odd"):
        doctor.doctor(cfg)
    out = capsys.readouterr().out
    assert (out.count("[FAIL]"), out.count("[ OK ]")) == (3, 0)


def test_capture_asks_for_the_bare_name_when_the_tool_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process then fails to start, which is what ``capture`` handles.

    Args:
        tmp_path: Working directory.
        monkeypatch: pytest's patcher.
    """
    seen: list[list[str]] = []

    def absent(argv: list[str], **_kwargs: object) -> None:
        """Record the vector and report that there is no such program.

        Args:
            argv: The argument vector.
            **_kwargs: Ignored.

        Raises:
            FileNotFoundError: Always.
        """
        seen.append(argv)
        raise FileNotFoundError

    monkeypatch.setattr(uv_module.shutil, "which", lambda _: None)
    monkeypatch.setattr(uv_module.subprocess, "run", absent)
    assert uv_module.capture("nope", "x", cwd=tmp_path) == ""
    assert seen == [["nope", "x"]]


def test_a_command_is_echoed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Before the output when it streams, and with the output when it is grouped.

    Args:
        tmp_path: Working directory.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(uv_module.subprocess, "call", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        uv_module.subprocess, "run", lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout="done\n")
    )
    for grouped in (False, True):
        uv_module.uv_run("pytest", cwd=tmp_path, grouped=grouped)
        assert capsys.readouterr().err.count("run pytest") == 1


def test_every_subprocess_call_leaves_status_and_output_to_its_caller() -> None:
    """``check=True`` would raise what nothing here catches, and uncaptured output reads as None."""
    calls = [
        {keyword.arg: ast.unparse(keyword.value) for keyword in node.keywords}
        for path in Path(rhiza_task.__file__).parent.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "subprocess.run"
    ]
    assert calls
    assert {call.get("check") for call in calls} == {"False"}
    assert all("stdout" in call or call.get("capture_output") in ("True", "capture") for call in calls)


def test_the_fence_drivers_report_a_crash_themselves(cfg: Config, recorder: Recorder) -> None:
    """Both are run unchecked, because a missing report says more than the exit status.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder, which writes no report.
    """
    scratch = cfg.root / "_tests" / "docs-examples"
    scratch.mkdir(parents=True)
    recorder.codes = [1, 1, 1]
    found = [fences.Fence("a.md", 1, "yaml", "a: 1"), fences.Fence("a.md", 5, "pycon", ">>> 1\n1")]
    assert fences._yaml_violations(found, cfg, scratch) is None
    assert fences._yaml_violations(found, cfg, scratch) is None
    assert fences._pycon_violations([found], cfg, scratch) == [
        "pycon_fences.py: the pycon checker did not finish (exit 1)"
    ]


def test_update_names_what_it_synced_to(
    cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no ref asked for, the commit message says so rather than ending in nothing.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(template, "_ensure_scripts", lambda _: cfg.root)
    template.update(cfg)
    assert "apply rhiza sync the pinned ref" in capsys.readouterr().out
    assert [call.kwargs["check"] for call in recorder.calls] == [False, True]


@pytest.mark.parametrize("args", [[], ["run"]])
def test_no_arguments_shows_the_help(args: list[str]) -> None:
    """Rather than an error about what is missing, and without completion options.

    Args:
        args: The command line.
    """
    out = CliRunner().invoke(cli.app, args).output
    assert "Usage" in out
    assert "Missing" not in out
    # The bare word: in CI the help is coloured, and the codes split `--install-completion`.
    assert "completion" not in out


def test_an_invalid_setting_is_quoted_whole_on_one_line(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever it holds: rich would read ``[/x]`` as markup and break a long line.

    Args:
        repo: The repository root.
        monkeypatch: pytest's patcher.
    """
    value = f"[/x]{'long ' * 40}end"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("RHIZA_TYPECHECKER", value)
    result = CliRunner().invoke(cli.app, ["run", "todos"])
    assert result.exit_code == 2
    assert result.output.count("\n") == 1
    assert value in result.output


def test_an_unreadable_settings_file_is_a_usage_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One line and status 2, as for an invalid setting, and not a traceback.

    Args:
        repo: The repository root.
        monkeypatch: pytest's patcher.
    """

    def refuse(*_args: object, **_kwargs: object) -> Config:
        """Fail as reading a file without permission does.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError(13, "Permission denied", "pyproject.toml")

    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli.Config, "load", refuse)
    result = CliRunner().invoke(cli.app, ["run", "todos"])
    assert result.exit_code == 2
    assert "Permission denied: 'pyproject.toml'" in result.output


def test_dist_check_names_the_licence_files_or_none(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The line is what a reader compares with the project, so it has to hold the real answer.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    (cfg.root / "pyproject.toml").write_text("[build-system]\nrequires = []\n")
    with_licence = dist.Artifact("a.tar.gz", "0.1.0", ("LICENSE",), {})
    without = dist.Artifact("a.whl", "0.1.0", (), {})
    monkeypatch.setattr(dist, "read_sdist", lambda *_: with_licence)
    monkeypatch.setattr(dist, "read_wheel", lambda *_a, **_k: without)
    monkeypatch.setattr(dist, "_rebuild", lambda *_: Path("a.whl"))
    monkeypatch.setattr(dist, "check", lambda *_: [])

    def build(*_args: str, **_kwargs: object) -> int:
        """Leave one archive of each kind.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Returns:
            Success.
        """
        (cfg.root / "dist").mkdir()
        for name in ("a.tar.gz", "a.whl"):
            (cfg.root / "dist" / name).touch()
        return 0

    monkeypatch.setattr(dist, "uv", build)
    dist.dist_check(cfg)
    out = capsys.readouterr().out
    assert "a.tar.gz: 0.1.0, License-File: LICENSE\n" in out
    assert "a.whl: 0.1.0, License-File: none\n" in out


@pytest.mark.parametrize("declared", [{"license": "MIT"}, {"license_file": "COPYING"}])
def test_rust_dist_check_names_either_form_of_licence(
    cfg: Config,
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    declared: dict[str, str],
) -> None:
    """A crate declares an expression or a file, and the line shows the one it has.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
        declared: The licence entry in cargo's metadata.
    """
    package = {"name": "demo", "version": "0.1.0", **declared}
    monkeypatch.setattr(rust, "_metadata", lambda _: {"target_directory": str(cfg.root / "target")})
    monkeypatch.setattr(rust, "_publishable", lambda _: [package])
    (cfg.root / "target" / "package").mkdir(parents=True)
    (cfg.root / "target" / "package" / "demo-0.1.0.crate").touch()
    rust.dist_check(cfg)
    assert f"demo-0.1.0.crate: license {next(iter(declared.values()))}\n" in capsys.readouterr().out


def test_clean_goes_on_when_a_git_command_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``git fetch`` fails without a network, and what ``git clean`` removed is still shown.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """
    seen: dict[str, object] = {}

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Fail every command that changes something.

        Args:
            argv: The command.
            **kwargs: Read for whether its output is hidden.

        Returns:
            The finished process.
        """
        seen[argv[1]] = kwargs["capture_output"]
        return subprocess.CompletedProcess(argv, int(argv[1] in {"clean", "fetch"}), "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: f"/tools/{name}")
    quality.clean(Config.load(root=tmp_path))
    assert seen["clean"] is False
    assert seen["fetch"] is False
    assert seen["for-each-ref"] is True


def test_the_hook_starts_directly_on_everything_but_windows() -> None:
    """The other tests set the value, so nothing else reads what this platform gave it."""
    assert setup.POSIX is (sys.platform != "win32")


def test_notebooks_are_exported_into_a_docs_folder_that_is_not_there(tmp_path: Path, recorder: Recorder) -> None:
    """A project can keep its notebooks elsewhere and have no other page.

    Args:
        tmp_path: pytest's temporary directory.
        recorder: Records what would have run.
    """
    (tmp_path / "nb").mkdir()
    (tmp_path / "nb" / "demo.py").write_text("import marimo\n", encoding="utf-8")
    book._export_notebooks(Config.load(root=tmp_path, marimo_folder="nb"))
    assert recorder.calls
    assert (tmp_path / "docs" / "notebooks").is_dir()
