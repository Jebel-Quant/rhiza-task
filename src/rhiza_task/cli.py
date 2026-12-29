"""The command line, generated from the registry rather than hand-maintained.

rhiza.mk builds its help by running awk over ``$(MAKEFILE_LIST)`` looking for ``##`` and
``##@`` comments -- a parser for a documentation convention that exists only because make
has no notion of a task description. Typer has one, so help text, sections, per-task help
and the "unknown task" error all come from the same registry the runner uses, and cannot
drift from it.
"""

from __future__ import annotations

import io
import json
import sys
from dataclasses import fields
from importlib.metadata import entry_points
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Column, Table

from . import __version__, runner
from .config import DEFAULT_CI_OS_MATRIX, LAYERS, Config
from .runner import Status
from .spec import REGISTRY, Task, lookup

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="rhiza developer tasks. Run `rhiza-task list` to see what is available.",
)
console = Console()
err = Console(stderr=True)

STATUS_COLOUR = {
    Status.OK: "green",
    Status.SKIPPED: "yellow",
    Status.FAILED: "red",
    Status.BLOCKED: "red",
}

RESERVED = frozenset({"list", "print", "run", "ci-os-matrix", "version"})
"""Subcommand names, so the bare-task shorthand in :func:`main` can tell them apart."""


def load_tasks() -> None:
    """Import every module registered under the ``rhiza_task.tasks`` entry-point group.

    Failures are reported and skipped rather than fatal: a broken third-party task module
    should not take the built-in gates down with it.
    """
    for entry in entry_points(group="rhiza_task.tasks"):
        try:
            entry.load()
        except Exception as exc:  # noqa: BLE001 - a plugin must not break the runner
            err.print(f"[yellow]could not load task module {escape(f'{entry.name}: {exc}')}[/yellow]")


@app.command("list")
def list_tasks(
    every_layer: bool = typer.Option(False, "--all", help="include other layers and unused bundles"),
) -> None:
    """Show the available tasks, grouped by section.

    A Go module is not helped by being shown ``benchmark`` and ``marimo-validate``, so the
    default is this repository's own layers plus the language-neutral tasks -- which is
    what the make layer showed, having synced exactly one language fragment. ``--all`` is
    for the question the make layer could not answer: what the other layers call things.

    The same argument applies to the bundles. A library with no Dockerfile, paper or slide
    deck is not helped by ``docker-build`` or ``presentation-pdf`` either, so a task whose
    ``applies`` says the repository does not use it is left out too, and dropped from the
    ``needs`` cell of the tasks that name it -- ``book`` lists ``paper`` only where there is
    one. ``--all`` shows everything again.

    Args:
        every_layer: Show every task, from every layer, whether or not this repository uses it.
    """
    cfg = None if every_layer else _config()
    layers = LAYERS if cfg is None else cfg.layers
    shown = {k: spec for k, spec in REGISTRY.items() if _shown(spec, cfg, layers, every_layer)}
    # The name is what a reader copies into the next command, so it is never shortened: rich cut
    # it to `validate-artifact-…` at 80 columns, the width it assumes for a pipe (#386). A long
    # word in the other columns continues on the next line rather than losing its end.
    others = (Column(header, overflow="fold") for header in ("section", "needs", "does"))
    table = Table(Column("task", no_wrap=True), *others, box=None, header_style="bold")
    for _, spec in sorted(shown.items(), key=lambda kv: (kv[1].section, kv[0])):
        needs = [n for n in spec.needs if (dep := lookup(n, layers)) is None or dep.key in shown]
        table.add_row(spec.name, spec.section, " ".join(needs), spec.help)
    console.print(table)


def _shown(spec: Task, cfg: Config | None, layers: tuple[str, ...], every_layer: bool) -> bool:
    """Return whether ``list`` prints *spec*.

    Args:
        spec: The task.
        cfg: The resolved config, or None when it did not resolve or ``--all`` was given --
            both of which show every bundle, the unresolvable case because a superset is the
            honest fallback.
        layers: The active layers.
        every_layer: Whether ``--all`` was given.

    Returns:
        False for a hidden task, a task from another layer, or one this repository does not use.
    """
    if spec.hidden:
        return False
    if every_layer:
        return True
    if spec.layer is not None and spec.layer not in layers:
        return False
    return cfg is None or spec.applies is None or spec.applies(cfg)


def _config() -> Config | None:
    """Resolve the config for ``list``, tolerating one that does not resolve.

    ``list`` is what you run *because* something is wrong, so a config error must not be
    the thing that stops it printing. Showing every layer and bundle is the honest
    fallback: it is a superset, and the alternative is showing nothing.

    Returns:
        The config, or None when it does not resolve.
    """
    try:
        return Config.load()
    except (ValueError, OSError) as exc:
        err.print(f"[yellow]could not resolve the config ({escape(str(exc))}); listing every layer[/yellow]")
        return None


def _load_or_exit(root: Path | None = None, *, strict: bool | None = None) -> Config:
    """Resolve the config, turning an invalid one into a usage error.

    Shared by every command that cannot do its job without a config, so that
    ``typechecker = "tpye"`` is one line and status 2 whichever of them meets it first.
    ``list`` is the exception and has :func:`_config` instead: it can still be useful.

    ``markup=False`` because the message quotes the user's own value, which may contain
    square brackets; ``soft_wrap=True`` so it stays one line in a CI log.

    Args:
        root: Repository root; defaults to the current directory.
        strict: The ``--strict`` flag, or None when it was not given.

    Returns:
        The resolved config.

    Raises:
        typer.Exit: With status 2 when the configuration is invalid.
    """
    try:
        return Config.load(root=root, strict=strict)
    except (ValueError, OSError) as exc:  # typechecker=tpye, or a file that cannot be read (#436)
        err.print(str(exc), style="red", markup=False, highlight=False, soft_wrap=True)
        raise typer.Exit(2) from exc


@app.command("print")
def print_setting(name: str) -> None:
    """Print one resolved setting, replacing make's ``print-%`` pattern rule.

    Args:
        name: A config field, spelled either way -- ``source_folder`` or ``SOURCE_FOLDER``.

    Raises:
        typer.Exit: With status 2 when the setting does not exist, or the config is invalid.
    """
    cfg = _load_or_exit()
    field = Config.field_for(name)
    # The declared fields rather than `hasattr`, which also found the methods: `print load`
    # showed a bound method and exited 0 (#388).
    if field not in {f.name for f in fields(cfg)}:
        err.print(f"[red]unknown setting: {escape(name)}[/red]")
        raise typer.Exit(2)
    value = getattr(cfg, field)
    # The builtin rather than rich: ``print`` is the command you reach for when a setting is
    # not doing what you expect, and what a script reads, so it must show the stored value and
    # nothing else. rich read the ``[python]`` in ``mkdocstrings[python]`` as a style tag, and
    # broke a value longer than 80 characters into several lines when piped (#373).
    print(" ".join(map(str, value)) if isinstance(value, tuple) else str(value))


@app.command("ci-os-matrix")
def ci_os_matrix() -> None:
    """Emit the CI OS matrix as a JSON array, for a GitHub Actions matrix input.

    Never emits ``[]``. A GitHub matrix with no OS in it does not fail the workflow -- it
    expands to zero jobs, so the ``test`` job disappears and CI goes green having run
    nothing. The retired make recipe guarded that with ``$(or $(RHIZA_CI_OS_MATRIX),
    ["ubuntu-latest"])`` and this is the same floor: after :func:`~rhiza_task.config`
    resolution an empty value can only come from an explicit ``RHIZA_CI_OS_MATRIX=[]``,
    which is a mistake in every case a caller has ever meant.

    Raises:
        typer.Exit: With status 2 when the configuration is invalid.
    """
    print(json.dumps(list(_load_or_exit().ci_os_matrix) or list(DEFAULT_CI_OS_MATRIX)))


@app.command("version")
def version() -> None:
    """Print the rhiza-task version."""
    console.print(__version__)


@app.command("run", no_args_is_help=True)
def run_tasks(
    names: list[str] = typer.Argument(..., help="Tasks to run, in order"),
    strict: bool = typer.Option(False, "--strict", help="Treat a skipped gate as a failure"),
    root: Path | None = typer.Option(None, "--root", help="Repository to operate on"),
) -> None:
    """Run one or more tasks, with their prerequisites.

    Args:
        names: Task names.
        strict: Fail rather than skip when a gate has nothing to measure.
        root: Repository root; defaults to the current directory.

    Raises:
        typer.Exit: With 0 when everything passed, 2 on a usage error, and otherwise the
            first failing task's own exit status -- pytest's 2 or 4, ``cargo``'s 101 --
            falling back to 1 when it has none. A usage error and a task that exited 2
            therefore share a status; the run summary above distinguishes them, and the
            alternative is discarding the code every consumer's CI wants.
    """
    cfg = _load_or_exit(root, strict=strict or None)

    try:
        state = runner.run(names, cfg)
    except runner.UnknownTaskError as exc:
        err.print(f"[red]{escape(exc.args[0])}[/red]  (try `rhiza-task list`)")
        raise typer.Exit(2) from exc

    console.print()
    for result in state.results:
        colour = STATUS_COLOUR[result.status]
        # Escaped, here and wherever else a message is interpolated: rich reads brackets as
        # style tags, so `[build-system]` vanished and an unmatched `[/x]` raised (#326).
        detail = f"  [dim]{escape(result.summary)}[/dim]" if result.summary else ""
        # One row per task, however long its message: a terminal wraps by itself, and a CI log
        # should not have rows broken at 80 characters (#373).
        console.print(f"[{colour}]{result.status.value:>8}[/{colour}]  {result.name}{detail}", soft_wrap=True)
    raise typer.Exit(state.exit_code())


def main() -> None:
    """Entry point. A bare ``rhiza-task <task>`` is shorthand for ``rhiza-task run <task>``.

    Not sugar -- it is the compatibility contract. The reusable workflows and a repo-owned
    forwarding ``Makefile`` both invoke ``rhiza-task test``, and a consumer's muscle memory
    is ``make test``. Requiring ``run`` would put a word between the two for no gain.

    Standard output is also told to escape what its encoding cannot hold, which is what Python
    does for standard error already. Redirected output on Windows is often cp1252, and one
    emoji in a TODO comment ended ``todos`` in a traceback (#363).

    And to write each line at once. Python holds piped output back while the tools write
    directly, so a CI log had every message of ours below the output it introduces (#411).
    """
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace", line_buffering=True)
    load_tasks()
    argv = sys.argv[1:]
    if argv and argv[0] not in RESERVED and not argv[0].startswith("-"):
        sys.argv = [sys.argv[0], "run", *argv]
    app()
