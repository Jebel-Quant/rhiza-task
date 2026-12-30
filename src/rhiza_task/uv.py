"""The ways rhiza reaches a tool, and nothing else.

Every recipe in the retired *Python* make layer used one of exactly three forms:

* ``uv <subcommand>`` -- uv itself (``venv``, ``sync``, ``lock --check``).
* ``uvx <tool>`` -- an isolated one-shot tool run: prek, bandit, semgrep, zensical,
  genbadge.
* ``uv run --with a --with b <tool>`` -- a tool run *against the project environment*,
  because it imports the project's own code: pytest, interrogate, hypothesis, ty, mypy.

deptry is the one tool that moved between them. The make layer ran it via ``uvx``, but it
reads the project's *installed* metadata to map a distribution to its import name
(``pyyaml`` to ``yaml``), so it now runs in the third form (#222).

The second and third are a real distinction that the make layer already gets right, so it
is preserved here rather than unified.

rust.mk and go.mk add a fourth: ``$(CARGO) nextest run``, ``$(GO) test`` -- a toolchain
binary that is already on PATH, because uv does not provision cargo or go and nothing here
pretends otherwise. :func:`tool` is that form. It shares this module's environment handling
and echoing rather than being a bare ``subprocess.call`` in each language module, so
``$ cargo clippy`` is printed the same way ``$ uvx bandit`` is.

go.mk contributes :func:`capture`, which returns *stdout* rather than an exit status, for a
task that needs a value back rather than a verdict: its licence gate interpolates
``go list -m`` into its own arguments. The public functions below are the list of forms. No
sentence here counts them, because every total in prose went stale when one was added (#131).

Two things disappear:

``install-uv`` as a *task*. bootstrap.mk curls ``https://astral.sh/uv/install.sh`` into
``./bin`` because make cannot assume uv exists. A process launched by ``uvx rhiza-task``
runs *because* uv exists, so nothing in this package can be the thing that provisions uv --
it would already be too late. The problem does not disappear with it, though: the make
layer's contract was that ``make <anything>`` works on a bare runner, so the bootstrap
lives on in the Makefile shim as three lines and one file target. What is gone is the 30
lines of probe-and-branch shell, and the ``bin/uv`` nobody ran directly.

The shell. Commands are argument vectors, never shell strings. rhiza.mk carries a 40-line
probe to detect make falling back to ``cmd.exe`` on Windows, because its recipes are
POSIX shell; with no shell there is nothing to detect.
"""

from __future__ import annotations

import os
import shutil

# Every call in this module is a fixed argument vector, and `shell=True` appears nowhere -- which
# is what bandit's B404 asks about. The reason sits here rather than on the suppression comment
# itself: bandit reads everything after that marker as a comma-separated list of test IDs, so a
# trailing explanation becomes one `Test in comment:` warning per word.
import subprocess  # nosec B404
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from .spec import Failed

BLUE = "\033[36m"
RESET = "\033[0m"

TOOL_NOT_FOUND = 127
"""The status a shell gives for a command it cannot find."""

TOOL_NOT_STARTED = 126
"""The status a shell gives for a command it finds and cannot run."""


def not_started(program: str, error: OSError) -> Failed:
    """Turn the system's refusal to start a program into a failed task.

    A traceback instead loses the run summary (#383, #400, #491).

    Args:
        program: The name or path it was started by.
        error: What the system said: there is no such file, it is not executable, or it was
            built for another machine.

    Returns:
        The failure to raise, in one line.

    Examples:
        >>> print(not_started("/opt/uv", FileNotFoundError(2, "No such file or directory", "/opt/uv")))
        uv not found
        >>> print(not_started("/opt/uv", PermissionError(13, "Permission denied", "/opt/uv")))
        uv cannot be started: [Errno 13] Permission denied: '/opt/uv'
    """
    name = Path(program).name
    if isinstance(error, FileNotFoundError):
        return Failed(TOOL_NOT_FOUND, f"{name} not found")
    return Failed(TOOL_NOT_STARTED, f"{name} cannot be started: {error}")


def _bin(name: str, env_var: str) -> str:
    """Resolve a uv executable, honouring an override.

    Args:
        name: ``uv`` or ``uvx``.
        env_var: The override variable, e.g. ``RHIZA_UV_BIN``.

    Returns:
        An absolute path when one is found, else the bare name, which :func:`_run` then
        reports as not found.
    """
    return os.environ.get(env_var) or shutil.which(name) or name


def _run(
    argv: Sequence[str],
    cwd: Path,
    env: Mapping[str, str] | None = None,
    unset: Sequence[str] = (),
    grouped: bool = False,
) -> int:
    """Run a command and return the exit status, streaming its output unless ``grouped``.

    Args:
        argv: The full argument vector.
        cwd: Working directory.
        env: Extra environment variables, merged over the current environment.
        unset: Variables to remove from the inherited environment, applied after ``env``.
        grouped: Hold the output back and print it, below the command, once the process has
            finished. For commands that run at the same time, whose lines would interleave.

    Returns:
        The process exit status.

    Raises:
        Failed: When there is no such program, or it cannot be started.
    """
    # Built as an explicitly typed dict rather than a `{**a, **b}` literal: subprocess's
    # `env` parameter is narrowly typed, and the inferred type of the literal is not
    # assignable to it.
    merged: dict[str, str] = dict(os.environ)
    merged.update(env or {})
    # Removal is its own parameter rather than an empty value in `env`, because an empty
    # string is not the same as absent to every reader: `dist-check` strips version
    # overrides such as SETUPTOOLS_SCM_PRETEND_VERSION, and a backend that tests for the
    # variable's presence would read "" as a version.
    for name in unset:
        merged.pop(name, None)
    # uv warns when VIRTUAL_ENV points somewhere other than the project venv. rhiza.mk
    # handles this with `unexport VIRTUAL_ENV`; this is the same fix.
    merged.pop("VIRTUAL_ENV", None)
    merged.setdefault("UV_NO_MODIFY_PATH", "1")
    echo = f"{BLUE}$ {' '.join(argv)}{RESET}\n"
    if not grouped:
        print(echo, end="", file=sys.stderr, flush=True)
    # `list(argv)` on its own line, not inlined into the call below. Inlined, the line held
    # two call nodes, and bandit runs every test against each: B603 fired on the subprocess
    # call and was suppressed, then returned None for `list(...)` and -- seeing B603 named in
    # the line's suppression comment -- warned `encountered (B603), but no failed test` on
    # every clean run. The suppression is live: B603 is a real finding here, low severity and
    # so below `bandit -ll`'s threshold. Hence one call per line rather than a deletion.
    command = list(argv)
    try:
        if not grouped:
            return subprocess.call(command, cwd=cwd, env=merged)  # noqa: S603  # nosec B603
        done = subprocess.run(  # noqa: S603  # nosec B603
            command,
            cwd=cwd,
            env=merged,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        # "No such file" is also what a missing working directory gives, or a script whose
        # interpreter is missing, and there the program itself is found: the caller gets those
        # as they are.
        if isinstance(exc, FileNotFoundError) and shutil.which(argv[0]):
            raise
        raise not_started(argv[0], exc) from exc
    # One print of one string, so that two threads finishing together cannot mix their blocks.
    print(f"{echo}{done.stdout}", end="", file=sys.stderr, flush=True)
    return done.returncode


def uv(
    *args: str,
    cwd: Path,
    check: bool = True,
    env: Mapping[str, str] | None = None,
    unset: Sequence[str] = (),
) -> int:
    """Run uv itself.

    Args:
        *args: uv subcommand and arguments, e.g. ``("sync", "--frozen")``.
        cwd: Working directory.
        check: Raise on non-zero rather than returning the status.
        env: Extra environment variables.
        unset: Inherited variables to remove. ``dist-check`` is the one caller: it rebuilds
            a wheel from the sdist with any version override taken away.

    Returns:
        The exit status.

    Raises:
        Failed: When ``check`` and uv exited non-zero.
    """
    code = _run([_bin("uv", "RHIZA_UV_BIN"), *args], cwd, env, unset)
    if check and code:
        raise Failed(code, f"uv {args[0] if args else ''} failed")
    return code


def uvx(
    tool: str,
    *args: str,
    cwd: Path,
    withs: Sequence[str] = (),
    python: str | None = None,
    from_: str | None = None,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run an isolated tool via ``uvx``.

    Args:
        tool: The tool spec, e.g. ``bandit`` or ``'zensical==0.1.8'``.
        *args: Arguments for the tool.
        cwd: Working directory.
        withs: Extra packages injected into the tool's environment. book.mk's
            ``MKDOCS_EXTRA_PACKAGES`` is the only current user.
        python: Interpreter for the tool itself. Usually omitted -- prek and the other
            language-neutral tools provision their own toolchains, which is why
            quality.mk was able to drop its ``-p ${PYTHON_VERSION}``.
        from_: The package providing *tool*, when the command is not named after it --
            ``cyclonedx-py`` ships in ``cyclonedx-bom``. Becomes ``--from``.
        check: Raise on non-zero rather than returning the status.
        env: Extra environment variables.

    Returns:
        The exit status.

    Raises:
        Failed: When ``check`` and the tool exited non-zero.
    """
    argv = [_bin("uvx", "RHIZA_UVX_BIN")]
    if python:
        argv += ["-p", python]
    for w in withs:
        argv += ["--with", w]
    if from_:
        argv += ["--from", from_]
    argv += [tool, *args]
    code = _run(argv, cwd, env)
    if check and code:
        raise Failed(code, f"{tool} failed")
    return code


def uv_run(
    tool: str,
    *args: str,
    cwd: Path,
    withs: Sequence[str] = (),
    no_project: bool = False,
    python: str | None = None,
    uv_args: Sequence[str] = (),
    check: bool = True,
    env: Mapping[str, str] | None = None,
    grouped: bool = False,
) -> int:
    """Run a tool against the project environment via ``uv run --with``.

    Args:
        tool: The executable, e.g. ``pytest``.
        *args: Arguments for the tool.
        cwd: Working directory.
        withs: Packages to inject, e.g. ``("pytest", "pytest-cov")``.
        no_project: Pass ``--no-project``, for a tool that must not see the project
            environment, such as marimo.mk's ``marimo`` target.
        python: Interpreter to run under, as ``uvx``'s parameter of the same name already
            does. Usually omitted -- a tool run against the project environment takes that
            environment's interpreter, which is the point of this form. ``update`` is the
            exception: the scripts it drives are a *different* project's, pinned by that
            project to one version, so the interpreter is theirs to name rather than the
            target repository's.
        uv_args: Flags for ``uv run`` itself, placed before the tool. ``marimo-validate``
            passes ``--script``, with the notebook as the tool. ``test-lowest`` and
            ``test-minimal`` are the other callers, and what the first passes is why this is
            one parameter rather than three:
            ``--isolated``, ``--resolution lowest-direct`` and the repository's
            ``uv_sync_args`` are a resolver mode plus the environment it is asked about, and
            none of them means anything without the others. ``no_project`` and ``python``
            stay named because each is a single decision with a single spelling -- a caller
            wanting one of those should keep using them rather than spelling the flag here.
        check: Raise on non-zero rather than returning the status.
        env: Extra environment variables.
        grouped: Print the output in one block at the end instead of streaming it, for calls
            made from several threads. The notebook export is the one case.

    Returns:
        The exit status.

    Raises:
        Failed: When ``check`` and the tool exited non-zero.
    """
    argv = [_bin("uv", "RHIZA_UV_BIN"), "run", *uv_args]
    if python:
        argv += ["--python", python]
    if no_project:
        argv.append("--no-project")
    for w in withs:
        argv += ["--with", w]
    argv += [tool, *args]
    code = _run(argv, cwd, env, grouped=grouped)
    if check and code:
        raise Failed(code, f"{tool} failed")
    return code


def tool(
    name: str,
    *args: str,
    cwd: Path,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run a toolchain binary that is expected to be on PATH.

    The Rust and Go layers' engines, which uv neither provisions nor knows about: cargo,
    rustup, go, and the binaries ``cargo-tools`` and ``go-tools`` install. Nothing is
    injected and nothing is isolated -- that is what makes it different from :func:`uvx`,
    not an oversight.

    Args:
        name: The executable, or an absolute path to one.
        *args: Its arguments.
        cwd: Working directory.
        check: Raise on non-zero rather than returning the status.
        env: Extra environment variables, e.g. ``RUSTDOCFLAGS``.

    Returns:
        The exit status.

    Raises:
        Failed: When ``check`` and the tool exited non-zero, or, whatever ``check`` says, when
            the tool is missing or cannot be started.
    """
    code = _run([shutil.which(name) or name, *args], cwd, env)
    if check and code:
        raise Failed(code, f"{Path(name).name} {args[0] if args else ''} failed".strip())
    return code


def capture(name: str, *args: str, cwd: Path, check: bool = False) -> str:
    """Run a tool and return its stdout, for a task that needs a value back.

    go.mk's licence gate brought it in: ``go-licenses check ./... --ignore "$(go list -m)"``
    -- without the module's own path, go-licenses walks the project's own packages and fails
    a freshly synced project for having no LICENSE of its own. Found by rhiza's e2e suite
    rather than by a dry run, which is why it is carried over rather than rediscovered.

    Decoded as UTF-8, not with the locale's encoding, which is what ``text=True`` means. The
    tools asked here write UTF-8 everywhere, and on a Windows machine a project folder named
    ``jürgen`` came back garbled, so the crate built in it was not found (#363).

    Args:
        name: The executable.
        *args: Its arguments.
        cwd: Working directory.
        check: Raise when the tool fails. For a question whose empty answer means something:
            ``gh`` with an invalid login read as "no releases" (#417).

    Returns:
        Stripped stdout, or an empty string when the tool failed or did not start.

    Raises:
        Failed: When ``check`` and the tool failed or did not start, with the first line of the
            tool's own message.
    """
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            [shutil.which(name) or name, *args],
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        if check:
            raise not_started(name, exc) from exc
        return ""
    if check and result.returncode:
        reason = next(iter(result.stderr.strip().splitlines()), "no message")
        raise Failed(result.returncode, f"{name} {args[0] if args else ''} failed: {reason}")
    return result.stdout.strip() if result.returncode == 0 else ""
