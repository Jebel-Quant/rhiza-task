"""Prerequisite resolution, guard evaluation, and outcome bookkeeping.

Small on purpose. make gave four behaviours for free, and this module is what buys them
back; nothing else belongs here.

1. **Dedup within one invocation.** Most gates name ``install`` as a prerequisite, and
   ``all`` aggregates several of those. Without a seen-set, ``rhiza-task all`` would sync
   the environment once for each.
2. **Depth-first ordering.** ``book`` needs ``test``, which needs ``install``.
3. **A failed prerequisite stops its dependents.** As make does, rather than running a
   gate against a half-built environment.
4. **A missing prerequisite is not an error.** book.mk declares ``test:: ; @:`` no-op
   stubs so ``book`` can depend on gates that may not have been synced; here a
   prerequisite absent from the registry is simply not run, and the stubs are gone.

Every name goes through :func:`~rhiza_task.spec.lookup` rather than a dict subscript, so
``test`` means pytest in a Python repository and ``cargo nextest`` in a crate. That is the
question the make layer answered by syncing exactly one language fragment. A prerequisite is
looked up in the layer of the task that names it first, so ``rust:all`` runs the Rust gates in
a repository whose Python layer would win the bare names (#314).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from .config import Config
from .spec import Failed, Measured, Skip, Task, lookup


class Status(StrEnum):
    """The four outcomes a task can have."""

    OK = "ok"
    SKIPPED = "skipped"
    FAILED = "failed"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class Result:
    """What happened to one task.

    Attributes:
        name: The task name.
        status: Its outcome.
        detail: Why, for anything other than :attr:`Status.OK`.
        code: The failing process's own exit status, carried from
            :class:`~rhiza_task.spec.Failed` so :meth:`Run.exit_code` can propagate it.
            0 for every outcome that is not a failure.
        measured: What an :attr:`Status.OK` gate reported measuring, when its tool gives a
            count. None for every other outcome, and for a gate with no count to give.
    """

    name: str
    status: Status
    detail: str = ""
    code: int = 0
    measured: Measured | None = None

    @property
    def summary(self) -> str:
        """Return the trailing text of this result's summary line.

        Returns:
            The detail when there is one, else the measured count, else empty.

        Examples:
            >>> Result("test", Status.OK, measured=Measured(412, "test")).summary
            '412 tests'
            >>> Result("fmt", Status.SKIPPED, "no .pre-commit-config.yaml").summary
            'no .pre-commit-config.yaml'
            >>> Result("typecheck", Status.OK).summary
            ''
        """
        return self.detail or (str(self.measured) if self.measured else "")


@dataclass
class Run:
    """One invocation: the results so far, and the tasks already attempted.

    Attributes:
        results: One entry per attempted task, in the order they finished.
        seen: Registry keys of the tasks already attempted.
        statuses: Each finished task's outcome by registry key. A bare name is not enough to
            find a prerequisite's: ``python:install`` and ``rust:install`` can share a run.
    """

    results: list[Result] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    statuses: dict[str, Status] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """Whether any task failed or was blocked.

        Returns:
            True when the invocation should exit non-zero.
        """
        return any(r.status in {Status.FAILED, Status.BLOCKED} for r in self.results)

    def status_of(self, name: str) -> Status | None:
        """Return the recorded status of a task, if it ran.

        Args:
            name: Task name.

        Returns:
            The status, or None when the task was not attempted.
        """
        return next((r.status for r in self.results if r.name == name), None)

    def exit_code(self) -> int:
        """Return the aggregate exit status: 0 when nothing failed or was blocked, else non-zero.

        The first real failure's own code is propagated where there is one, so a caller can
        still distinguish e.g. pytest's 2 from a gate that merely exited 1. "First real"
        means the first :attr:`Status.FAILED` entry: a :attr:`Status.BLOCKED` dependent has
        no process of its own, and the failure that blocked it is recorded earlier in the
        list, so it is the one that speaks. Anything outside a shell's 1-255 range -- a
        code of 0, or the negative signal number ``subprocess`` reports for a killed child
        -- collapses to 1, since it cannot be handed to ``exit`` as-is.

        Returns:
            0 when nothing failed or was blocked; else the first failing task's exit status,
            or 1 when that status is unusable.

        Examples:
            An empty run, and a run whose only entry is a skip, both succeed -- a skip is
            an outcome, not a failure, and ``--strict`` is the switch that changes that:

            >>> state = Run()
            >>> state.exit_code()
            0
            >>> state.results.append(Result("fmt", Status.SKIPPED, "no .pre-commit-config.yaml"))
            >>> state.failed, state.exit_code()
            (False, 0)

            A failure, and the dependent it blocks, are both non-zero -- and pytest's own 2
            is what the run exits with, not a flattened 1:

            >>> state.results.append(Result("test", Status.FAILED, "tests failed", 2))
            >>> state.results.append(Result("book", Status.BLOCKED, "prerequisite failed: test"))
            >>> state.failed, state.exit_code()
            (True, 2)
            >>> state.status_of("book") is Status.BLOCKED
            True
            >>> state.status_of("todos") is None
            True

            A failure with no usable code of its own -- a guard's own verdict rather than a
            child process's, or a blocked dependent standing alone -- is 1:

            >>> Run([Result("doctor", Status.FAILED, "missing or outdated: uv")]).exit_code()
            1
            >>> Run([Result("book", Status.BLOCKED, "prerequisite failed: test")]).exit_code()
            1
        """
        if not self.failed:
            return 0
        code = next((r.code for r in self.results if r.status is Status.FAILED), 1)
        return code if 1 <= code <= 255 else 1


class UnknownTaskError(KeyError):
    """A requested task does not exist in this repository's layers.

    A type of its own so that the CLI can tell a typo from a ``KeyError`` raised inside a
    task, which it reported as an unknown task too (#374). Still a ``KeyError``, because that
    is what :func:`run` has always raised.
    """


def run(names: list[str], cfg: Config) -> Run:
    """Run the named tasks and their prerequisites, in order.

    Args:
        names: Task names, as typed on the command line.
        cfg: The resolved config.

    Returns:
        The completed :class:`Run`.

    Raises:
        UnknownTaskError: When an explicitly requested task does not exist *in this repository's
            layers*. Only for requested names -- an unknown prerequisite is skipped,
            whereas an unknown request is a typo and should say so.
    """
    specs = {n: lookup(n, cfg.layers) for n in names}
    unknown = [n for n in names if specs[n] is None]
    if unknown:
        msg = f"unknown task{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}"
        raise UnknownTaskError(msg)

    run_state = Run()
    for spec in specs.values():
        if spec is not None:
            _run_one(spec, cfg, run_state)
    return run_state


def _needs(spec: Task, cfg: Config) -> list[Task]:
    """Resolve a task's prerequisites, trying its own layer before the repository's order.

    Without the first step, ``rust:all`` in a repository with both manifests resolved every
    shared name to the Python gate, ran no Rust gate, and reported ``ok`` (#314). A neutral
    task has no layer of its own, so its prerequisites follow the repository's order.

    Args:
        spec: The task whose prerequisites to resolve.
        cfg: The resolved config.

    Returns:
        The registered prerequisites, in declaration order. A name nothing registers is left
        out, since a missing prerequisite is not an error.
    """
    layers = (spec.layer, *cfg.layers) if spec.layer else cfg.layers
    return [need for name in spec.needs if (need := lookup(name, layers)) is not None]


def _run_one(spec: Task, cfg: Config, state: Run) -> None:
    """Run one task after its prerequisites, recording the outcome.

    Args:
        spec: The task.
        cfg: The resolved config.
        state: The invocation state, appended to in place.
    """
    # The registry key, not the requested name: `rust:test` and `test` are one task in a
    # crate, and a run that named both would otherwise run it twice.
    if spec.key in state.seen:
        return
    state.seen.add(spec.key)

    for need in _needs(spec, cfg):
        _run_one(need, cfg, state)
    result = _outcome(spec, cfg, state)
    state.results.append(result)
    state.statuses[spec.key] = result.status


# Three functions, one question each: `_run_one` decides whether and when a task runs,
# `_outcome` which :class:`Status` it ends with, and `_measure` whether it measured anything.
# Every outcome is decided here and recorded by the single append above, so a new
# :class:`Status` is one branch in this function. Returning the result rather than appending
# it is what keeps it that way: each path has to produce exactly one line of the summary.
def _outcome(spec: Task, cfg: Config, state: Run) -> Result:
    """Run one task whose prerequisites have been attempted, and say how it ended.

    Args:
        spec: The task.
        cfg: The resolved config.
        state: The invocation state, read for the prerequisites' outcomes.

    Returns:
        The task's one result.
    """
    blocked = [n.name for n in _needs(spec, cfg) if state.statuses.get(n.key) in {Status.FAILED, Status.BLOCKED}]
    if blocked:
        return Result(spec.name, Status.BLOCKED, f"prerequisite failed: {', '.join(blocked)}")
    try:
        measured = _measure(spec, cfg)
    except Skip as exc:
        # The strict switch is the whole reason Skip is a distinct outcome rather than a
        # warning printed on the way to exit 0.
        if cfg.strict:
            return Result(spec.name, Status.FAILED, f"skipped under --strict: {exc}")
        return Result(spec.name, Status.SKIPPED, str(exc))
    except Failed as exc:
        return Result(spec.name, Status.FAILED, str(exc), exc.code)
    return Result(spec.name, Status.OK, measured=measured)


def _measure(spec: Task, cfg: Config) -> Measured | None:
    """Check the guards, run the body, and refuse a count of zero.

    A zero count is raised as :class:`~rhiza_task.spec.Skip` rather than recorded as ok,
    because it is the same fact a guard reports -- there was nothing to measure -- found
    after the tool ran rather than before. Making it a skip is what lets ``--strict`` fail
    it with no second mechanism (#236): a guard can only see the inputs, and a satisfied
    guard over input the tool then ignored used to be a green run that measured nothing.

    Args:
        spec: The task.
        cfg: The resolved config.

    Returns:
        What the body reported measuring, or None when it gives no count.

    Raises:
        Skip: When a guard is unmet, the body skips, or the body measured zero.
    """
    for guard in spec.guards:
        guard.check(cfg.root, cfg.folders)
    measured = spec.run(cfg)
    if measured is not None and measured.count == 0:
        raise Skip(f"measured {measured}")
    return measured
