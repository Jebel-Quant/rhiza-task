"""The CLI surface, including the bare-task shorthand that the Makefile shim relies on."""

from __future__ import annotations

import dataclasses
import io
import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rhiza_task import cli
from rhiza_task.config import Config
from rhiza_task.spec import Skip

runner = CliRunner()


def test_list_shows_every_task() -> None:
    """``list`` replaces the awk help parser, and names the real gates."""
    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    for expected in ("test", "typecheck", "rhiza-test", "book", "doctor"):
        assert expected in result.stdout


def test_list_never_shortens_a_task_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name has to be complete to be typed, and 80 columns is what a pipe gets (#386).

    Args:
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import REGISTRY

    monkeypatch.setenv("COLUMNS", "80")
    out = runner.invoke(cli.app, ["list", "--all"]).stdout
    assert "…" not in out
    listed = {line.split()[0] for line in out.splitlines() if line.strip()}
    assert {spec.name for spec in REGISTRY.values() if not spec.hidden} <= listed


def test_print_resolves_either_spelling(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``print`` accepts the make variable name or the field name.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.chdir(repo)
    assert "src" in runner.invoke(cli.app, ["print", "SOURCE_FOLDER"]).stdout
    assert "src" in runner.invoke(cli.app, ["print", "source_folder"]).stdout
    # RHIZA_CHECKS is the one name where the prefix is part of the field, not a prefix.
    monkeypatch.setenv("RHIZA_CHECKS", "pkg.test_naming")
    assert "pkg.test_naming" in runner.invoke(cli.app, ["print", "RHIZA_CHECKS"]).stdout


def test_print_rejects_an_unknown_setting(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A typo is a usage error, not an empty line.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.chdir(repo)
    assert runner.invoke(cli.app, ["print", "nonsense"]).exit_code == 2


@pytest.mark.parametrize("name", ["load", "path", "folders", "field_for", "__class__"])
def test_print_rejects_what_config_has_besides_settings(repo: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A method or a property of ``Config`` is not a setting (#388).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
        name: An attribute that is not a field.
    """
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["print", name])
    assert result.exit_code == 2
    assert result.stdout == ""


def test_print_answers_for_every_setting(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each declared field prints.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.config import Config

    monkeypatch.chdir(repo)
    for field in dataclasses.fields(Config):
        assert runner.invoke(cli.app, ["print", field.name]).exit_code == 0


def test_ci_os_matrix_emits_json(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The matrix must be parseable by GitHub Actions' ``fromJSON``.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text('RHIZA_CI_OS_MATRIX=["ubuntu-latest","windows-latest"]\n')
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["ci-os-matrix"])
    assert json.loads(result.stdout) == ["ubuntu-latest", "windows-latest"]


def test_ci_os_matrix_never_emits_an_empty_array(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicitly empty setting floors to the default rather than to zero jobs.

    GitHub does not fail a workflow over an empty matrix; it expands it to no jobs at all,
    so the gate goes green having tested nothing.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text("RHIZA_CI_OS_MATRIX=[]\n")
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["ci-os-matrix"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == ["ubuntu-latest"]


def test_ci_os_matrix_ignores_an_empty_environment_override(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The consumer's ``.rhiza/.env`` still answers when the workflow exports an empty var.

    This is the contract rhiza_ci.yml's ``generate-matrix`` job depends on once it calls
    the CLI instead of ``make -f .rhiza/rhiza.mk -s ci-os-matrix``.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text('RHIZA_CI_OS_MATRIX=["macos-latest"]\n')
    monkeypatch.setenv("RHIZA_CI_OS_MATRIX", "")
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["ci-os-matrix"])
    assert json.loads(result.stdout) == ["macos-latest"]


def test_unknown_task_exits_two_and_suggests_list(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A typo names itself and points at ``list``, rather than doing nothing.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "tset"])
    assert result.exit_code == 2


@pytest.mark.parametrize("args", [["run", "typecheck"], ["print", "source_folder"], ["ci-os-matrix"]])
def test_invalid_config_exits_two(repo: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> None:
    """A bad setting is a one-line usage error, reported before any tool is provisioned.

    Every command that needs a config, not only ``run``: ``print`` and ``ci-os-matrix`` let
    the ``ValueError`` escape as a traceback with status 1 (#288).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
        args: The command line under test.
    """
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text("TYPECHECKER=tpye\n")
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr.splitlines() == ["typechecker must be one of ty, mypy, both (got 'tpye')"]


def test_bare_task_is_rewritten_to_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """``rhiza-task test`` becomes ``rhiza-task run test``.

    This is the compatibility contract, not sugar: the reusable workflows and the Makefile
    shim both invoke ``rhiza-task <task>``.

    Args:
        monkeypatch: pytest's patcher.
    """
    seen: list[list[str]] = []
    monkeypatch.setattr(cli, "app", lambda: seen.append(list(__import__("sys").argv)))
    monkeypatch.setattr("sys.argv", ["rhiza-task", "test", "--strict"])
    cli.main()
    assert seen == [["rhiza-task", "run", "test", "--strict"]]


@pytest.mark.parametrize("subcommand", sorted(cli.RESERVED))
def test_reserved_subcommands_are_not_rewritten(subcommand: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real subcommand is passed through untouched.

    Args:
        subcommand: One of the reserved names.
        monkeypatch: pytest's patcher.
    """
    seen: list[list[str]] = []
    monkeypatch.setattr(cli, "app", lambda: seen.append(list(__import__("sys").argv)))
    monkeypatch.setattr("sys.argv", ["rhiza-task", subcommand])
    cli.main()
    assert seen == [["rhiza-task", subcommand]]


def test_a_broken_task_module_does_not_break_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A third-party plugin that fails to import is reported, not fatal.

    Args:
        monkeypatch: pytest's patcher.
    """

    class Boom:
        """A stand-in entry point that raises on load."""

        name = "boom"

        def load(self) -> None:
            """Fail to import.

            Raises:
                ImportError: Always.
            """
            msg = "no such module"
            raise ImportError(msg)

    monkeypatch.setattr(cli, "entry_points", lambda group: [Boom()])
    cli.load_tasks()  # must not raise


def test_run_reports_each_outcome_and_exits_zero(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A successful run prints one line per task and exits 0.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import task

    @task("t-cli-ok", "succeeds", section="Test")
    def ok(cfg: Config) -> None:
        """Do nothing successfully.

        Args:
            cfg: Unused.
        """

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-ok"])
    assert result.exit_code == 0
    assert "ok" in result.stdout
    assert "t-cli-ok" in result.stdout


def test_run_exits_one_on_failure(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing gate exits non-zero, so CI notices.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Failed, task

    @task("t-cli-bad", "fails", section="Test")
    def bad(cfg: Config) -> None:
        """Fail.

        Args:
            cfg: Unused.

        Raises:
            Failed: Always.
        """
        raise Failed(1, "nope")

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-bad"])
    assert result.exit_code == 1
    assert "failed" in result.stdout


def test_run_propagates_the_failing_task_s_own_status(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``typer.Exit`` carries the task's own 2, not a flattened 1.

    The end of the chain :class:`~rhiza_task.spec.Failed` starts: a consumer's CI reads
    this process's status and nothing else.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Failed, task

    @task("t-cli-code", "fails the way pytest fails", section="Test")
    def collection_error(cfg: Config) -> None:
        """Fail with pytest's collection-error status.

        Args:
            cfg: Unused.

        Raises:
            Failed: Always, with code 2.
        """
        raise Failed(2, "tests failed")

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-code"])
    assert result.exit_code == 2
    assert "failed" in result.stdout


def test_root_option_targets_another_repository(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """``--root`` operates on a repository other than the working directory.

    Args:
        repo: The throwaway repository.
        tmp_path_factory: pytest's directory factory.
    """
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text("SOURCE_FOLDER=marker\n")
    from rhiza_task.config import Config

    assert Config.load(root=repo).source_folder == "marker"
    assert Config.load(root=elsewhere).source_folder == "src"


def test_list_shows_this_repository_s_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Go module is shown Go's gates, not Python's testing extras.

    The make layer got this for free by syncing exactly one language fragment; a CLI
    carrying all three has to decide, and showing a Go developer ``benchmark`` and
    ``hypothesis-test`` would be showing them tasks that cannot run.

    The absence is asserted on the *section* rather than on a task name, because every task
    in that section is also a prerequisite of ``book`` -- which is language-neutral, so its
    ``needs`` cell names them in a Go module too. A bare ``"benchmark" not in stdout`` reads
    like the same claim and is false for a reason that has nothing to do with layers.
    ``COLUMNS`` is set because the check is on rendered text: at a narrower width rich wraps
    the section cell and the two-word name never appears whole.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    (tmp_path / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")

    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    assert "go-tools" in result.stdout
    assert "Testing extras" not in result.stdout
    assert "fmt" in result.stdout  # the neutral tasks answer everywhere

    every = runner.invoke(cli.app, ["list", "--all"])
    assert "Testing extras" in every.stdout
    assert "cargo-tools" in every.stdout


def test_list_leaves_out_bundles_this_repository_does_not_use(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A library with no Dockerfile or paper is not shown ``docker-build`` or ``paper``.

    ``book`` names ``paper`` as a prerequisite, so the ``needs`` cell is asserted on as
    well: a hidden task that still appeared there would be advertised all the same.
    ``--all`` is the way back to everything, and adding the Dockerfile brings Docker back.

    Args:
        repo: The throwaway repository, with no bundle files.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.chdir(repo)
    monkeypatch.setenv("COLUMNS", "200")

    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    for section in ("Docker", "Git LFS", "Paper", "Presentation"):
        assert section not in result.stdout
    assert "hypothesis-test paper" not in result.stdout
    assert "GitHub Helpers" in result.stdout

    every = runner.invoke(cli.app, ["list", "--all"])
    for section in ("Docker", "Git LFS", "Paper", "Presentation"):
        assert section in every.stdout
    assert "hypothesis-test paper" in every.stdout

    (repo / "docker").mkdir()
    (repo / "docker" / "Dockerfile").write_text("FROM scratch\n")
    assert "docker-build" in runner.invoke(cli.app, ["list"]).stdout


def test_list_never_shows_a_hidden_task(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``hidden`` wins over ``--all``: it is not a bundle filter but "not for humans".

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import task

    @task("t-cli-hidden", "plumbing", section="Test", hidden=True)
    def plumbing(cfg: Config) -> None:
        """Do nothing, out of sight.

        Args:
            cfg: Unused.
        """

    monkeypatch.chdir(repo)
    for argv in (["list"], ["list", "--all"]):
        assert "t-cli-hidden" not in runner.invoke(cli.app, argv).stdout


def test_run_blocked_task_exits_one(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task whose prerequisite failed is blocked; the CLI exits 1.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Failed, task

    @task("t-cli-broken-req", "always fails", section="Test")
    def broken_req(cfg: Config) -> None:
        """Fail.

        Args:
            cfg: Unused.

        Raises:
            Failed: Always.
        """
        raise Failed(1, "boom")

    @task("t-cli-downstream", "depends on the failure", section="Test", needs=("t-cli-broken-req",))
    def downstream(cfg: Config) -> None:
        """Should not run.

        Args:
            cfg: Unused.
        """

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-downstream"])
    assert result.exit_code == 1
    assert "blocked" in result.stdout


def test_run_skipped_task_exits_zero(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A skipped gate is green in lenient mode; the CLI exits 0.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Guard, task

    @task("t-cli-skipped", "skips via guard", section="Test", guards=(Guard("marimo_folder"),))
    def skipped(cfg: Config) -> None:
        """Should be skipped by the guard.

        Args:
            cfg: Unused.
        """

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-skipped"])
    assert result.exit_code == 0
    assert "skipped" in result.stdout


def test_run_skipped_under_strict_exits_one(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--strict`` turns a skip into a failure; the CLI exits 1.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Guard, task

    @task("t-cli-strict-skip", "skips via guard", section="Test", guards=(Guard("marimo_folder"),))
    def strict_skip(cfg: Config) -> None:
        """Should be skipped by the guard, then escalated by --strict.

        Args:
            cfg: Unused.
        """

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "--strict", "t-cli-strict-skip"])
    assert result.exit_code == 1
    assert "failed" in result.stdout


def test_run_propagates_the_failing_tasks_exit_code(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task's own exit code reaches the process exit status.

    The CLI boundary is where propagation would be lost if it were lost anywhere: pytest
    exits 5 for "no tests collected", and ``rhiza-task run`` exits 5 too, so a caller
    reading ``$?`` sees what the gate actually reported.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Failed, task

    @task("t-cli-exits-5", "fails with a distinctive code", section="Test")
    def exits_5(cfg: Config) -> None:
        """Fail with exit code 5.

        Args:
            cfg: Unused.

        Raises:
            Failed: Always, with code 5.
        """
        raise Failed(5, "no tests collected")

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-exits-5"])
    assert result.exit_code == 5


def test_version_prints_the_package_version(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``version`` is what a consumer's CI echoes to record which pin it ran.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task import __version__

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_list_survives_a_config_it_cannot_resolve(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``list`` is what you run *because* something is wrong, so it must still print.

    A config error resolving the layers falls back to showing every layer -- a superset,
    where the alternative is showing nothing at the moment the user most needs the list.

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    (repo / ".rhiza").mkdir()
    (repo / ".rhiza" / ".env").write_text("TYPECHECKER=tpye\n")
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    # Every layer, not just Python's: the fallback is deliberately a superset.
    for expected in ("cargo-tools", "go-tools", "test"):
        assert expected in result.stdout


def test_print_keeps_a_long_value_on_one_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A script reading a setting gets it in one piece, whatever the console width (#373).

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    value = " ".join(f"package-{number}" for number in range(40))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("MKDOCS_EXTRA_PACKAGES", value)
    assert runner.invoke(cli.app, ["print", "mkdocs_extra_packages"]).stdout == f"{value}\n"


def test_a_long_message_stays_on_its_summary_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The summary has one row per task, so a CI log can be searched by line (#373).

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import task

    reason = " ".join(["because"] * 40)

    @task("t-long", "skip at length", section="Test")
    def long(cfg: object) -> None:
        """Skip with a long reason.

        Args:
            cfg: Unused.

        Raises:
            Skip: Always.
        """
        raise Skip(reason)

    monkeypatch.setenv("COLUMNS", "80")
    result = runner.invoke(cli.app, ["run", "t-long", "--root", str(tmp_path)])
    assert f" skipped  t-long  {reason}\n" in result.stdout


def test_output_the_console_cannot_encode_is_escaped(monkeypatch: pytest.MonkeyPatch) -> None:
    """An emoji on a cp1252 stdout is escaped rather than ending the run (#363).

    Args:
        monkeypatch: pytest's patcher.
    """
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    monkeypatch.setattr(sys, "argv", ["rhiza-task", "todos"])
    monkeypatch.setattr(cli, "app", lambda: print("ship it \N{ROCKET}, J\N{LATIN SMALL LETTER U WITH DIAERESIS}rgen"))
    cli.main()
    sys.stdout.flush()
    assert raw.getvalue().strip() == b"ship it \\U0001f680, J\xfcrgen"


def test_a_message_is_written_before_the_tool_after_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool writes past Python's buffer, so what was printed before it must be out by then (#411).

    Args:
        monkeypatch: pytest's patcher.
    """
    raw = io.BytesIO()
    seen: list[bytes] = []

    def app() -> None:
        """Print a message, then note what a tool started now would write after."""
        print("[INFO] starting")
        seen.append(raw.getvalue().strip())

    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="utf-8"))
    monkeypatch.setattr(sys, "argv", ["rhiza-task", "todos"])
    monkeypatch.setattr(cli, "app", app)
    cli.main()
    assert seen == [b"[INFO] starting"]


def test_a_key_error_inside_a_task_is_not_an_unknown_task(tmp_path: Path) -> None:
    """A bug in a task body is raised as itself, not blamed on the command line (#374).

    Args:
        tmp_path: The repository root.
    """
    from rhiza_task.spec import task

    @task("t-key-error", "look up a missing key", section="Test")
    def broken(cfg: object) -> None:
        """Raise the way a missing environment variable does.

        Args:
            cfg: Unused.

        Raises:
            KeyError: Always.
        """
        raise KeyError("DEPLOY_TOKEN")

    result = runner.invoke(cli.app, ["run", "t-key-error", "--root", str(tmp_path)])
    assert isinstance(result.exception, KeyError)
    assert result.exit_code == 1
    assert "rhiza-task list" not in result.output


def test_output_that_is_not_a_text_wrapper_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """A program that replaced stdout with a plain stream still gets the output.

    Args:
        monkeypatch: pytest's patcher.
    """
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "argv", ["rhiza-task", "version"])
    monkeypatch.setattr(cli, "app", lambda: print("printed"))
    cli.main()
    assert stream.getvalue() == "printed\n"


def test_the_module_entry_point_exposes_main() -> None:
    """``python -m rhiza_task`` works in a checkout with no console script installed.

    Importing the module is enough to assert the wiring: ``__name__`` is
    ``rhiza_task.__main__`` rather than ``__main__``, so the guard does not fire and no
    CLI runs.
    """
    from rhiza_task import __main__ as entry

    assert entry.main is cli.main


def test_run_prints_what_a_gate_measured(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An ok gate's count is on its summary line, where a skip's reason would be (#236).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import Measured, task

    @task("t-cli-measures", "reports a count", section="Test")
    def measures(cfg: Config) -> Measured:
        """Report forty-two files.

        Args:
            cfg: Unused.

        Returns:
            Forty-two files.
        """
        return Measured(42, "file")

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "t-cli-measures"])
    assert result.exit_code == 0
    assert "t-cli-measures  42 files" in result.stdout


@pytest.mark.parametrize(
    ("args", "message"),
    [(["run", "nope[/x]"], "unknown task: nope[/x]"), (["print", "nope[/x]"], "unknown setting: nope[/x]")],
)
def test_a_name_in_brackets_is_a_usage_error_not_a_traceback(
    repo: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], message: str
) -> None:
    """An unmatched closing tag in what the user typed used to raise ``MarkupError`` (#326).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
        args: The command line.
        message: The error expected on stderr, brackets intact.
    """
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    assert message in result.stderr


def test_the_run_summary_keeps_bracketed_text(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``dist-check`` names ``[build-system]``, which rich dropped as a style tag (#326).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
    """
    from rhiza_task.spec import task

    @task("bracketed", "skip naming a table", section="Test")
    def bracketed(cfg: Config) -> None:
        """Skip with a message that holds a TOML table name.

        Args:
            cfg: The resolved config.

        Raises:
            Skip: Always.
        """
        raise Skip("no [build-system] in pyproject.toml")

    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["run", "bracketed"])
    assert result.exit_code == 0
    assert "no [build-system] in pyproject.toml" in result.stdout


def test_warnings_keep_bracketed_text(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The two warnings quote an exception, whose text is not this package's to choose (#326).

    Args:
        repo: The throwaway repository.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """

    class Broken:
        """An entry point whose module raises on import."""

        name = "third-party"

        def load(self) -> None:
            """Fail with a message holding an unmatched closing tag.

            Raises:
                ImportError: Always.
            """
            raise ImportError("bad [/x]")

    monkeypatch.setattr(cli, "entry_points", lambda group: [Broken()])
    cli.load_tasks()
    assert "third-party: bad [/x]" in capsys.readouterr().err

    (repo / "pyproject.toml").write_text('[tool.rhiza-task]\ntypechecker = "[/x]"\n')
    monkeypatch.chdir(repo)
    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    assert "[/x]" in result.stderr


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
