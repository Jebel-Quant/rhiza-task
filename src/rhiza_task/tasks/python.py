"""The Python language layer: python.mk, as tasks.

python.mk is 312 lines, over half of the synced make. Most of it converts to the
declarative form in :mod:`rhiza_task.spec`; ``test`` is the one recipe that does not, and
it is written out in full below.

``complexity`` is the one task here with no make ancestor. It lives in this module because
radon is a Python tool and the gate is therefore Python-layer, even though its section is
``Quality`` alongside the neutral gates it reads like.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path

from ..config import Config
from ..spec import REGISTRY, Failed, Guard, Measured, Skip, task
from ..uv import uv, uv_run, uvx
from .quality import PYTHON_SOURCE, TEST_FILES, install_hooks
from .reports import cobertura_files, cyclonedx_documents, junit_tests

TEST_TOOLS_FILE = Path(__file__).parent / "testtools" / "requirements.txt"
"""Where the versions ``test`` and ``coverage`` run at are written.

A requirements file and not a tuple here, because dependabot can raise it (#467).
"""

PYTEST_PINS = tuple(TEST_TOOLS_FILE.read_text(encoding="utf-8").split())
"""What ``test`` and ``coverage`` inject: pytest and its plugins, each at an exact version.

Exact for the reason ``ty_version`` in :mod:`rhiza_task.config` gives: a release of any of
them must not change a gate's verdict on an unchanged repository. They win over the version a
project locks, because uv puts ``--with`` packages in front of the project's environment.
"""

PYTEST_WITHS = (
    "pytest>=9.1.0",
    "pytest-cov>=5.0.0",
    "pytest-xdist>=3.5.0",
    "pytest-html>=4.1.0",
    "pytest-timeout>=2.2.0",
    "pytest-mock>=3.12.0",
)
"""What ``test-lowest`` injects: the packages of :data:`PYTEST_PINS`, at minimum versions.

A named tuple of packages rather than a literal in the call, so CI and this package's own
tests can assert on it. The make recipe's six ``--with`` flags are invisible to anything
but a human reading the recipe.

**The floors are there for the resolution.** ``test-lowest`` runs these six through
``--resolution lowest-direct``, which applies to every *direct* requirement including the
injected ones, and a bare ``pytest`` there resolves to the oldest release uv can see --
``pytest 2.0.0``, whose sdist does not build -- so the gate fails on its own instrumentation
without ever reaching the floors it was asked about. Each name therefore carries the oldest version this package is
willing to run a suite with.

They bound the *instrumentation* and nothing else, which is the boundary to know before
reading a failure: ``--with`` is an overlay uv resolves separately from the project, so a
floor here cannot rescue a bare name in the manifest under test -- and should not. A
requirement a repository declares without a lower bound has no floor for this gate to read
back, and saying so is the gate working.

The pytest floor is set by the template's ``pytest.ini``, not by this package: since rhiza
v1.14.2 it carries ``strict_markers`` / ``strict_config`` as ini keys under
``--strict-config``, and pytest 8 rejects both as unknown, so every ``test-lowest`` run at
``pytest 8.0.0`` failed before collecting a test. 9.1 rather than 9.0 because 9.0.0-9.0.2
also ignore ``--strict-markers`` / ``--strict-config`` when they arrive through ``addopts``.

That makes them a claim, and the claim is read back rather than asserted: ``ci.yml``'s
``python-layer`` runs ``test-lowest`` against a real project on Linux and Windows, which is
where a floor that cannot actually run ``-n auto`` shows up.
"""

PYTEST_INTERNAL_ERROR = 3
"""pytest's INTERNALERROR.

Distinct from test failure (1), interruption (2) and usage error (4), which is what makes
retrying on it safe: it means the *runner* broke during worker or session teardown -- the
xdist ``worker_workerfinished`` KeyError, or a pytest-html report-write race -- not that a
test failed.
"""

MAX_ATTEMPTS = 2

LOWEST_DIRECT = ("--isolated", "--resolution", "lowest-direct")
"""How ``test-lowest`` asks uv for the floors, and why it asks in an ephemeral environment.

``--resolution lowest-direct`` is the gate itself: every direct requirement resolves to the
oldest version its specifier allows and every transitive one to the newest, so what fails is
a floor that was never true rather than a dependency somebody else moved.

``--isolated`` is what keeps the answer free of charge. Without it uv re-resolves the
*project* environment in place -- it says so, ``Ignoring existing lockfile due to change in
resolution mode`` -- and leaves both ``.venv`` and ``uv.lock`` downgraded when the gate
finishes. On a runner that is invisible; on a developer's machine it is a gate that rewrites
a tracked file and silently changes what every later task runs against. An ephemeral
environment costs one resolve per invocation and leaves nothing behind.
"""


# `setup` first, and in all three layers: a native library needed to *build* a wheel has to
# be on the machine before `uv sync`, not after it. See tasks/setup.py for why the hook is
# anchored on `install` rather than run by the workflows.
@task("install", "create the venv and sync dependencies", section="Python", layer="python", needs=("setup",))
def install(cfg: Config) -> None:
    """Create ``.venv`` if absent, sync from the lock file, install the git hooks.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the project has no ``pyproject.toml``.
        Failed: When the lock file is out of sync, or a step exits non-zero.
    """
    venv = cfg.root / ".venv"
    if not venv.is_dir():
        uv("venv", "--python", cfg.python_version, str(venv), cwd=cfg.root)
    else:
        print(f"[INFO] using existing virtual environment at {venv}")

    if not (cfg.root / "pyproject.toml").is_file():
        raise Skip("no pyproject.toml")

    frozen: tuple[str, ...] = ()
    if (cfg.root / "uv.lock").is_file():
        # python.mk runs this check, swallows its output and prints three lines of
        # guidance on failure. The check is worth keeping; the guidance belongs with it
        # rather than in a shell heredoc.
        if uv("lock", "--check", cwd=cfg.root, check=False):
            raise Failed(1, "uv.lock is out of sync with pyproject.toml -- run `uv lock`")
        frozen = ("--frozen",)

    # --inexact: leave packages uv did not manage in place instead of pruning them on
    # every run, so repeated task invocations do not churn the environment. Per-task
    # tooling is provisioned on the fly by uv.py, so there is no separate step for it.
    uv("sync", *cfg.uv_sync_args, "--inexact", *frozen, cwd=cfg.root)

    install_hooks(cfg)


@task(
    "test",
    "run all tests",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(TEST_FILES,),
)
def test(cfg: Config) -> Measured | None:
    """Run the suite with coverage, retrying once on a pytest-internal teardown error.

    This is the recipe that justifies a real language. In python.mk it is a 40-line shell
    ``while :; do ... done`` inside a make recipe, with ``$$`` escaping on every variable,
    ``set --`` used to build the argument list because make cannot hold an array, and the
    retry condition spelled ``if [ $$status -ne 3 ]; then exit $$status; fi``.

    ``--junitxml`` is there for the count alone: it is the one report pytest writes that
    says how many tests ran, which is what the run summary prints and what ``--strict``
    refuses at zero (#236). ``_tests`` is removed first, so it is always this run's.

    Args:
        cfg: The resolved config.

    Returns:
        How many tests ran, read from the JUnit report.

    Raises:
        Failed: When pytest reports test failures, or reports an internal error twice.
    """
    reports = cfg.root / "_tests"
    shutil.rmtree(reports, ignore_errors=True)

    args = [*_pytest_args(cfg)]
    if cfg.path("source_folder").is_dir():
        args += coverage_args(cfg)
    else:
        # Not a Skip: the tests exist and must run. Only coverage is unavailable.
        print(f"[WARN] source folder '{cfg.source_folder}' not found; running without coverage")
    args += ["--html=_tests/html-report/report.html", "--junitxml=_tests/junit.xml"]

    for attempt in range(1, MAX_ATTEMPTS + 1):
        # Stale data first: a crashed run can leave a corrupt .coverage file, which then
        # reports a false 0% on the next run.
        for stale in _coverage_data(cfg.root):
            stale.unlink(missing_ok=True)
        (reports / "html-coverage").mkdir(parents=True, exist_ok=True)
        (reports / "html-report").mkdir(parents=True, exist_ok=True)

        code = uv_run("pytest", *args, cwd=cfg.root, withs=PYTEST_PINS, check=False)
        if code != PYTEST_INTERNAL_ERROR:
            break
        if attempt == MAX_ATTEMPTS:
            raise Failed(code, f"pytest reported an internal (teardown) error {attempt}x")
        print(f"[WARN] pytest exited {code} (xdist teardown race); retrying {attempt + 1}/{MAX_ATTEMPTS}")

    # Outside the loop so a type checker can see every path ends in a raise or a return:
    # the loop only leaves by `break` or by raising, which mypy cannot infer from `range`.
    if code:
        raise Failed(code, "tests failed")
    return junit_tests(reports / "junit.xml")


@task(
    "coverage",
    "measure coverage and write _tests/coverage.xml",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(
        TEST_FILES,
        PYTHON_SOURCE,
    ),
)
def coverage(cfg: Config) -> Measured | None:
    """Run the suite for its coverage reports.

    python.mk has no ``coverage`` target: its ``test`` recipe carries the ``--cov`` flags,
    so the Cobertura file CI uploads and ``book`` badges is a side effect of the test gate.
    rust.mk and go.mk both name ``coverage`` separately, and the gate-parity contract lists
    it for all three layers -- so the Python layer grows the name it was missing rather than
    the other two losing it.

    It is not a second test run in any meaningful sense: same suite, same floor, same
    output path. What it buys is a caller that wants the report without asserting anything
    about the HTML test report, and one name that means the same thing in all three layers.

    Args:
        cfg: The resolved config.

    Returns:
        How many source files the Cobertura report covers.
    """
    (cfg.root / "_tests" / "html-coverage").mkdir(parents=True, exist_ok=True)
    report = cfg.root / "_tests" / "coverage.xml"
    for stale in (*_coverage_data(cfg.root), report):
        stale.unlink(missing_ok=True)
    uv_run("pytest", *_pytest_args(cfg), *coverage_args(cfg), cwd=cfg.root, withs=PYTEST_PINS)
    return cobertura_files(report)


@task(
    "test-lowest",
    "run the tests against the oldest dependencies the manifest allows",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(TEST_FILES,),
)
def test_lowest(cfg: Config) -> None:
    """Run the suite with every direct dependency resolved to its declared floor.

    A declared floor is a claim -- ``typer>=0.16`` says the package works with typer 0.16 --
    and ``--frozen`` everywhere else means nothing reads it back: the lock file resolves
    whatever is newest, so a floor can be years stale while every gate stays green.

    **It is a task rather than a workflow step, and that is the whole of #169.** rhiza's
    ``lowest-deps`` job called plain ``uv`` because there was nothing here to call, and a
    caller that bypasses the task graph bypasses ``setup`` with it -- so a repository whose
    ``local-setup.sh`` provisions a native binary got a green ``test`` and a red
    ``lowest-deps`` on identical code, reporting a resolution problem that was really a
    missing ``dot`` on the runner. Arriving through ``install`` puts this gate back inside
    the single insertion point :mod:`rhiza_task.tasks.setup` documents, which is the whole
    argument for anchoring the hook there.

    Three things it shares rather than restates, because the job it replaces restated all
    three by hand and the copy had already drifted by one flag:

    * ``_pytest_args``, so the suite is selected the way ``test`` and ``coverage`` select it.
    * :data:`PYTEST_WITHS`, so ``-n auto`` has an xdist to run under -- see that constant for
      why its floors exist and why they are invisible anywhere else.
    * :attr:`~rhiza_task.config.Config.uv_sync_args`, because "which of the manifest's
      optional pieces count" is the same question ``install`` asks, and a repository that
      answered it once has answered it here.

    No coverage flags, deliberately. The subject is whether the suite *runs* at the floors,
    and a coverage floor here would either report what ``test`` already reported or give this
    gate a second way to go red that has nothing to do with resolution.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When pytest reports test failures.
    """
    uv_run(
        "pytest",
        *_pytest_args(cfg),
        cwd=cfg.root,
        withs=PYTEST_WITHS,
        uv_args=(*LOWEST_DIRECT, *cfg.uv_sync_args),
    )


MINIMAL_ENVIRONMENT = ("--isolated", "--no-default-groups")
"""How ``test-minimal`` asks uv for the core dependencies and nothing else.

``uv run`` installs no extra unless asked, so ``--no-default-groups`` is the one flag that
takes something *away*: the ``dev`` group and every other default group. ``--isolated``
puts the result in an ephemeral environment, so the trimmed set never replaces the synced
``.venv`` the other gates run against. :attr:`~rhiza_task.config.Config.uv_sync_args` is
deliberately *not* passed: it names the optional pieces ``install`` adds, which are what
this gate leaves out.
"""

IMPORT_TEST = "test_rhiza_imports.py"
"""The test ``test-minimal`` runs: rhiza's ``python-core`` ships it into ``tests/``.

It imports every module under the source folder, finding them on disk rather than through
``__init__``, so a module-level import of an optional package fails there by name.
"""

MINIMAL_WITHS = tuple(pin for pin in PYTEST_PINS if pin.startswith("pytest=="))
"""The one package ``test-minimal`` adds to the core dependencies.

The same version ``test`` runs, from :data:`PYTEST_PINS`. Nothing else: no xdist, no timeout, no
coverage, because each extra package is one more thing that could satisfy a missing import by
accident.
"""


@task(
    "test-minimal",
    "import every module with only the core dependencies installed",
    section="Python",
    layer="python",
    needs=("setup",),
    guards=(Guard("tests_folder", glob=IMPORT_TEST, reason=f"no {IMPORT_TEST} in the tests folder"),),
)
def test_minimal(cfg: Config) -> Measured | None:
    """Run the import test in an environment holding only the project's required dependencies.

    Every other gate runs in the environment ``install`` syncs, extras and groups included,
    so a module that imports an optional package at load time passes all of them and fails
    for every user of the plain package (rhiza#1904, cvxcla v3.0.0). ``deps`` does not catch
    it either: deptry counts a package in an extra as declared.

    Only the import test runs, not the suite: a downstream test is free to import a test-only
    package at the top of its file, and running the suite here would fail every repository
    that does. No coverage floor, because the code paths behind optional packages are meant
    to go unrun.

    It needs ``setup`` rather than ``install``: the ephemeral environment does not read
    ``.venv``, so a sync would be wasted, but a native library the build needs still has to
    be on the machine (#169).

    Args:
        cfg: The resolved config.

    Returns:
        How many tests ran, read from the JUnit report.

    Raises:
        Failed: When a module does not import.
    """
    report = cfg.root / "_tests" / "junit-minimal.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    uv_run(
        "pytest",
        f"{cfg.tests_folder}/{IMPORT_TEST}",
        f"--junitxml={report.relative_to(cfg.root)}",
        cwd=cfg.root,
        withs=MINIMAL_WITHS,
        uv_args=MINIMAL_ENVIRONMENT,
    )
    return junit_tests(report)


def _coverage_data(root: Path) -> list[Path]:
    """List the data files a previous coverage run left at the repository root.

    Two patterns rather than ``.coverage*``, which also matches ``.coveragerc``: every
    ``test`` run deleted a consumer's committed configuration, and measured without it (#333).

    Args:
        root: The repository root.

    Returns:
        ``.coverage`` and the per-process ``.coverage.<host>.<pid>`` shards, where present.
    """
    return [path for pattern in (".coverage", ".coverage.*") for path in root.glob(pattern)]


def _pytest_args(cfg: Config) -> list[str]:
    """Return the arguments both pytest-running gates share.

    Args:
        cfg: The resolved config.

    Returns:
        Parallelism, the per-test timeout, and the two folders the testing extras own.
    """
    return [
        "-n",
        "auto",
        # Here rather than in pytest.ini, because these are the runs that provision
        # pytest-timeout (PYTEST_PINS, PYTEST_WITHS) -- see ``test_timeout`` in config.py.
        f"--timeout={cfg.test_timeout}",
        f"--ignore={cfg.tests_folder}/benchmarks",
        f"--ignore={cfg.tests_folder}/stress",
    ]


def coverage_args(cfg: Config) -> list[str]:
    """Return the ``--cov`` flags, including the Cobertura path the other layers write to.

    Shared by ``test`` and ``coverage`` so the two cannot drift: ``_tests/coverage.xml`` is
    the file book.mk's badge step reads and CI uploads, and rust.mk and go.mk go out of
    their way to write it at exactly that path.

    Args:
        cfg: The resolved config.

    Returns:
        The coverage flags.
    """
    return [
        *(f"--cov={folder}" for folder in cfg.source_folders),
        "--cov-report=term",
        "--cov-report=html:_tests/html-coverage",
        "--cov-report=json:_tests/coverage.json",
        "--cov-report=xml:_tests/coverage.xml",
        f"--cov-fail-under={cfg.coverage_fail_under}",
    ]


@task(
    "typecheck",
    "run ty and/or mypy (typechecker = ty | mypy | both)",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(PYTHON_SOURCE,),
)
def typecheck(cfg: Config) -> None:
    """Run the configured type checker(s) over the source folder.

    The make recipe is a shell ``case`` with four branches, the fourth of which validates
    the setting and errors. Validation moved to :meth:`Config.__post_init__`, so an
    invalid value fails before a tool is provisioned, and what is left is a loop.

    **What each checker is provisioned *as* is a setting, and it has to be.** The ``--with``
    here used to carry the bare name, so the gate ran whatever was newest at the moment it
    ran -- and for a 0.0.x checker that is not a detail: one consumer saw a single warning
    locally, where ``--with ty`` reused the ty their lock file supplied, and twenty-four
    errors on a runner that had none to reuse, on the same commit. An unchanged repository
    could go from green to red overnight, and two machines could disagree about it on the
    same day. See #170 and #281, and ``ty_version`` in :mod:`rhiza_task.config` for why both
    checkers are pinned by default.

    Args:
        cfg: The resolved config.
    """
    checkers = ("ty", "mypy") if cfg.typechecker == "both" else (cfg.typechecker,)
    for checker in checkers:
        # The asymmetry is preserved from python.mk: mypy runs --strict, ty does not.
        # `--error-on-warning` is ty's current default, spelled out because `ty_version` is a
        # setting: ty has changed what a warning-only run exits with before, and a consumer on
        # another version would otherwise get a gate that shows warnings and passes. The flag
        # pins the meaning to "any diagnostic fails", whichever ty runs (jebel-quant/rhiza#1833).
        ty_args = ("check", "--error-on-warning", *cfg.source_folders)
        args = ty_args if checker == "ty" else ("--strict", *cfg.source_folders)
        # Unlike python.mk, both checkers are provisioned at an exact version. See `ty_version`
        # in config.py for why -- both are settings, so a consumer needing another answer
        # changes it rather than the task.
        requirement = f"ty{cfg.ty_version}" if checker == "ty" else f"mypy{cfg.mypy_version}"
        uv_run(checker, *args, cwd=cfg.root, withs=(requirement,))


@task(
    "security",
    "run the bandit security scan",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(PYTHON_SOURCE,),
)
def security(cfg: Config) -> None:
    """Scan the source folder with bandit.

    The scan scope lives in ``.bandit`` rather than in this argument list, so that every
    runner -- this task, the pre-commit hook, CI -- sees the same one. ``--ini`` is passed
    only when that file exists: python.mk passes it unconditionally, and bandit treats a
    missing ini as a usage error, so a project without one gets a red gate reporting a
    configuration problem as if it were a security finding.

    ``security`` does not mean the same thing in all three layers, and the asymmetry is
    inherited rather than introduced here. Rust runs ``cargo deny check advisories`` and Go
    runs ``govulncheck ./...`` -- both scan *dependencies* against an advisory database.
    Bandit is SAST: it lints the source this repository owns and never looks at what is
    installed. So Python, which has the largest advisory surface of the three, is the one
    layer whose ``security`` gate is not a dependency scan.

    No ``pip-audit`` here is a decision taken upstream, not an omission: ``jebel-quant/rhiza``
    dropped it in #1416 along with rhiza-tools, and pins its absence with a test
    (``tests/docs/test_doc_consistency.py`` -- "pip-audit is deliberately not wired up;
    this pins the fact the gate depends on"). This module is owned by this repository and
    nothing syncs it, so adding a scan here is *possible* -- but it would put a gate in
    consumers' CI that the template they also follow says is not there, and a transitive
    advisory with no fix available would then fail a run the template would have passed.
    Closing the gap belongs upstream, where both halves move together. Recorded here so
    the next reader does not have to rediscover which of the two it is.

    What that argument covers is the *shipped task*, and it is worth being precise about the
    limit, because the paragraph above used to be the only note on the subject and so read as
    "nothing anywhere audits dependencies". This repository does audit its own: ``weekly.yml``
    exports the committed lockfile and runs ``pip-audit`` over it on a schedule. Nothing about
    that reaches a consumer -- no task name, no prerequisite of ``all``, nothing a
    ``uvx rhiza-task`` invocation can find -- which is exactly why it is a workflow job and not
    the two lines it would take to add here.

    So the gap is closed for this repository, and *this task* stays closed to it for consumers.
    The argument above is about ``security`` and ``all``: a scan here would turn red on
    upgrade for every consumer. It does not reach a task that nothing runs unless a consumer
    names it, which is what :func:`audit` is. A consumer who wants the dependency question
    asked runs ``audit`` themselves, and no gate they already have changes (#244).

    Args:
        cfg: The resolved config.
    """
    ini = ("--ini", ".bandit") if (cfg.root / ".bandit").is_file() else ()
    # Provisioned at `bandit_version`, through `--from` so the command is still `bandit`. An
    # empty setting means the bare name, which is whatever is newest. See config.py for why
    # the gate tools are pinned (#242).
    pin = f"bandit{cfg.bandit_version}" if cfg.bandit_version else None
    uvx("bandit", "-r", *cfg.source_folders, "-ll", "-q", *ini, from_=pin, cwd=cfg.root)


AUDIT_REQUIREMENTS = "_tests/audit-requirements.txt"

SELECTING_FLAGS = frozenset(
    {"--all-extras", "--all-groups", "--all-packages", "--no-default-groups", "--no-dev", "--only-dev"}
)
"""The ``uv sync`` flags without a value that choose what is installed."""

SELECTING_OPTIONS = frozenset({"--extra", "--no-extra", "--group", "--no-group", "--only-group", "--package"})
"""The ones that take a value, as the next argument or after ``=``."""


@task(
    "audit",
    "scan the locked dependencies for known advisories",
    section="Python",
    layer="python",
    guards=(Guard(file="uv.lock"),),
)
def audit(cfg: Config) -> None:
    """Check the locked dependencies against the advisory database with pip-audit.

    This is the dependency half of what Rust's ``security`` (``cargo deny check
    advisories``) and Go's (``govulncheck``) already ask. Python's ``security`` is bandit,
    which lints the repository's own source and never reads what is installed. #53 and
    #109 settled that pip-audit does not go into ``security``, and the docstring there says
    why. That argument is about a gate a consumer already runs. This task is outside ``all``
    and has no ``needs``, so it runs only when someone names it, and upgrading changes no
    verdict a consumer had before (#244).

    It reads the **lock**, not the venv, the same way ``weekly.yml``'s job does: export the
    frozen resolution as a requirements file, then audit that. So the answer is about what
    the repository pins, independent of what happens to be installed on the machine. That
    is also why it needs no ``install``, and why a repository with no ``uv.lock`` skips
    rather than failing, because ``--frozen`` has nothing to read.

    ``--no-emit-workspace`` rather than ``--no-emit-project``, which leaves out only the
    root: every other member of a uv workspace was exported as ``-e ./member``, and pip-audit
    refuses an editable requirement, so the task failed whatever was locked (#350). What the
    members themselves depend on is still exported.

    The extras and groups are the ones ``install`` selects, not always all of them: uv refuses
    to export extras that a project declares as conflicting (#432). ``--no-hashes``, because
    with hashes pip wants one for every requirement and a git dependency has none, so nothing
    was audited at all (#431). pip-audit now lists such a dependency as skipped.

    pip-audit runs under the project's Python. It reads the environment markers in the export
    for its own interpreter, and ``uvx`` picks any: on 3.14, a vulnerable dependency marked
    ``python_version < "3.13"`` was left out of a 3.12 project's audit without a word (#430).

    pip-audit is provisioned with ``uvx`` rather than declared, for the reason ``yaml`` in
    ``docs-examples`` is: a runtime dependency is an install cost every consumer pays on
    every invocation, for a task most never run.

    Args:
        cfg: The resolved config.
    """
    target = cfg.root / AUDIT_REQUIREMENTS
    target.parent.mkdir(parents=True, exist_ok=True)
    uv(
        "export",
        "--frozen",
        *_selection(cfg.uv_sync_args),
        "--no-emit-workspace",
        "--no-hashes",
        "--format",
        "requirements-txt",
        "-o",
        AUDIT_REQUIREMENTS,
        cwd=cfg.root,
    )
    uvx("pip-audit", "-r", AUDIT_REQUIREMENTS, python=cfg.python_version, cwd=cfg.root)


def _selection(flags: Sequence[str]) -> list[str]:
    """Return the ``uv sync`` flags that choose dependencies, which ``uv export`` takes as well.

    The others, such as ``--no-install-project``, say how to install and are refused there.

    Args:
        flags: The configured ``uv_sync_args``.

    Returns:
        The selecting flags among them, in order, each with its value.
    """
    kept: list[str] = []
    for position, flag in enumerate(flags):
        if flag in SELECTING_FLAGS or flag.split("=", 1)[0] in SELECTING_OPTIONS:
            # An option written without `=` has its value in the next argument.
            kept += flags[position : position + (2 if flag in SELECTING_OPTIONS else 1)]
    return kept


@task("deps", "run deptry over the contributed folders", section="Python", layer="python", needs=("install",))
def deps(cfg: Config) -> None:
    """Check declared dependencies against actual imports.

    ``DEPTRY_FOLDERS`` and ``DEPTRY_IGNORE`` were make accumulators that each bundle
    appended to, which worked only because of include order. Here the folder set is
    *derived*: the source folder when it exists, plus the marimo folder when the marimo
    tasks are registered and that folder exists. DEP004 (misplaced development dependency)
    is ignored for the same reason marimo.mk ignores it -- notebooks legitimately import
    development dependencies.

    deptry runs in the project environment (``uv run --with deptry``), not via ``uvx``. It
    maps each declared distribution to its import name by reading *installed* metadata, so
    in an isolated env it guesses the distribution name and reports ``pyyaml``/``yaml`` or
    ``scikit-learn``/``sklearn`` as both missing (DEP001) and unused (DEP002) -- leaving every
    consumer to maintain ``[tool.deptry.package_module_name_map]`` by hand (#222).

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When no contributed folder exists.
    """
    folders = [cfg.source_folder] if cfg.path("source_folder").is_dir() else []
    folders += cfg.extra_source_folders
    ignores = list(cfg.deptry_ignore)
    if "marimo" in REGISTRY and cfg.path("marimo_folder").is_dir():
        folders.append(cfg.marimo_folder)
        ignores += ["--ignore", "DEP004"]
    if not folders:
        raise Skip("no deptry folders")
    uv_run("deptry", *folders, *ignores, cwd=cfg.root, withs=(f"deptry{cfg.deptry_version}",))


CYCLONEDX_PY = "cyclonedx-bom==7.6.0"
"""The package that provides ``cyclonedx-py``, of the major the flags below are written for.

Exact since #484, so that one ``rhiza-task`` version writes one kind of SBOM.
"""

SBOM_FILE = "sbom.cdx.json"
"""Where ``sbom`` writes, in every layer -- so a release attaches one path whatever the language."""


@task("sbom", "write a CycloneDX SBOM of the synced environment", section="Python", layer="python", needs=("install",))
def sbom(cfg: Config) -> Measured:
    """Describe what ``install`` synced into ``.venv``, as CycloneDX JSON (#1847).

    The environment is named explicitly. ``cyclonedx-py environment`` with no path
    describes the interpreter it runs under -- inside ``uvx`` that is the tool's own
    isolated environment, not the project's -- so an SBOM generated that way lists
    cyclonedx-bom's dependencies and none of the project's.

    Args:
        cfg: The resolved config.

    Returns:
        How many CycloneDX documents were written -- one, or zero when the tool wrote none.
    """
    target = cfg.root / SBOM_FILE
    target.unlink(missing_ok=True)
    uvx(
        "cyclonedx-py",
        "environment",
        "--pyproject",
        "pyproject.toml",
        "--of",
        "JSON",
        "-o",
        SBOM_FILE,
        str(cfg.root / ".venv"),
        from_=CYCLONEDX_PY,
        cwd=cfg.root,
    )
    return cyclonedx_documents([target])


@task("license", "scan for copyleft licences", section="Python", layer="python", needs=("install",))
def license_(cfg: Config) -> None:
    """Fail on GPL/LGPL/AGPL among the installed distributions.

    ``--partial-match`` is load-bearing: without it pip-licenses compares against the whole
    licence string, and ``GPL`` never equals a real classifier such as "GNU General Public
    License v2 or later (GPLv2+)", so the gate passed with a GPL package installed.

    The docutils exemption is derived rather than accumulated. marimo depends on docutils,
    which is offered under a *choice* of licences and reports all of them as one string --
    "BSD License; GNU General Public License (GPL); Public Domain". pip-licenses has no
    notion of *or*, so ``--partial-match`` fires on the copyleft option even where a
    permissive one is taken.

    Args:
        cfg: The resolved config.
    """
    ignored = list(cfg.license_ignore_packages)
    if "marimo" in REGISTRY and "docutils" not in ignored:
        ignored.append("docutils")
    args = [f"--fail-on={';'.join(cfg.license_fail_on)}", "--partial-match"]
    if ignored:
        # --ignore-packages errors on a bare flag, so it is omitted entirely when nothing
        # is exempted.
        args += ["--ignore-packages", *ignored]
    uv_run("pip-licenses", *args, cwd=cfg.root, withs=(f"pip-licenses{cfg.pip_licenses_version}",))


@task(
    "docs-coverage",
    "check docstring coverage with interrogate",
    section="Python",
    layer="python",
    needs=("install",),
    guards=(PYTHON_SOURCE,),
)
def docs_coverage(cfg: Config) -> None:
    """Enforce :attr:`Config.docs_coverage_fail_under` over the source and test folders.

    The floor was the literal ``100`` until it became a setting; it still *defaults* to
    100, so a repo that configures nothing is gated exactly as it was. The field's own
    comment carries why it is now askable.

    Args:
        cfg: The resolved config.
    """
    folders = [f for f in (*cfg.source_folders, cfg.tests_folder) if (cfg.root / f).is_dir()]
    uv_run(
        "interrogate",
        "-vv",
        "--fail-under",
        str(cfg.docs_coverage_fail_under),
        "--ignore-init-method",
        "--ignore-magic",
        *folders,
        cwd=cfg.root,
        withs=(f"interrogate{cfg.interrogate_version}",),
    )


@task(
    "complexity",
    "fail on a block above the cyclomatic-complexity ceiling",
    section="Quality",
    layer="python",
    guards=(PYTHON_SOURCE,),
)
def complexity(cfg: Config) -> Measured:
    """Fail when any block's cyclomatic complexity exceeds :attr:`Config.complexity_max`.

    The one task here that is not a python.mk port. It exists because this repository's own
    convention -- a C-ranked block carries a comment arguing why the flat form is preferred
    -- committed to a *number* in ``config.py``, and nothing read it back. A stated ceiling
    that only a human checks is the same shape as a doctest no gate executes: correct today,
    stale-proof only by discipline, in the one place growth is expected.

    Why the report goes through a file rather than a pipe: radon's verdict is a number per
    block, so the gate has to read its output, and ``-O`` is how radon hands output to
    something other than a terminal. That keeps the invocation a fixed argument vector with
    no shell and no capturing variant of :func:`~rhiza_task.uv.uvx` -- the same reason every
    other call in this package is one.

    ``closures`` is deliberately not walked. radon only fills it under ``--show-closures``,
    which is not passed, so a nested function's complexity is already counted in its
    parent's -- walking the empty list would suggest a coverage this gate does not have.

    Args:
        cfg: The resolved config.

    Returns:
        How many files radon scored. A file it could not parse is not counted -- see
        :func:`_over_ceiling` for why it is not a failure either.

    Raises:
        Skip: When radon produced no report, so nothing was measured.
        Failed: When at least one block is above the ceiling, or the report cannot be read.
    """
    report = cfg.root / "_tests" / "complexity.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    # Stale data first, for the reason `test` unlinks `.coverage*`: a report left by an
    # earlier run would be read as this run's verdict if radon failed to write.
    report.unlink(missing_ok=True)

    pin = f"radon{cfg.radon_version}" if cfg.radon_version else None
    uvx("radon", "cc", *cfg.source_folders, "--json", "--output-file", str(report), from_=pin, cwd=cfg.root)
    if not report.is_file():
        raise Skip("radon wrote no report")

    scored = _scores(report)
    over = _over_ceiling(scored, cfg.complexity_max)
    for label, score in over:
        print(f"{label}: {score}")
    if over:
        raise Failed(1, f"{len(over)} block(s) above the complexity ceiling of {cfg.complexity_max}")
    print(f"[INFO] no block above the complexity ceiling of {cfg.complexity_max}")
    return Measured(sum(isinstance(blocks, list) for blocks in scored.values()), "file")


def _scores(report: Path) -> dict[str, object]:
    """Read radon's JSON report.

    Args:
        report: Where radon wrote it.

    Returns:
        What radon says about each file, by path.

    Raises:
        Failed: When it is not the JSON object radon writes, so the ceiling cannot be checked.
    """
    try:
        scored = json.loads(report.read_text(encoding="utf-8"))
    except ValueError:  # what a decoding error and a JSON error both are
        scored = None
    if not isinstance(scored, dict):
        raise Failed(1, f"radon's report {report.name} cannot be read, so the ceiling cannot be checked")
    return scored


def _over_ceiling(measured: dict[str, object], ceiling: int) -> list[tuple[str, int]]:
    """Return the blocks above ``ceiling``, worst first.

    radon keys its JSON by path, and the value is either a list of blocks or -- for a file
    it could not parse -- a dict carrying an ``error``. The dict is skipped rather than
    raised on: an unparseable file is ruff's finding to report, and failing the complexity
    gate for it would put one syntax error behind two red gates.

    Args:
        measured: radon's parsed ``cc --json`` output.
        ceiling: The highest complexity a block may have.

    Returns:
        ``(label, complexity)`` pairs, highest complexity first, then by label so the
        ordering is total and the output is diffable between runs.
    """
    over: list[tuple[str, int]] = []
    for path, blocks in measured.items():
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            score = int(block["complexity"])
            if score <= ceiling:
                continue
            qualified = f"{block['classname']}.{block['name']}" if block.get("classname") else block["name"]
            over.append((f"{path}:{block['lineno']} {qualified}", score))
    return sorted(over, key=lambda item: (-item[1], item[0]))


# `complexity` is deliberately *not* a prerequisite below, and the reason is semver rather
# than doubt about the gate. `all` is the aggregate every consumer's CI invokes, so adding a
# prerequisite to it fails builds in repositories that changed nothing -- a breaking change
# shipped as a feature. A consumer opts in by naming it, in `all`'s own `[tool.rhiza-task]`
# repo or in a workflow step, and this repository does the latter in ci.yml's `gates` job.
#
# Stated here for the reason ci.yml states the same thing about `semgrep`: a reader has to
# be able to tell "outside `all` on purpose" from "forgotten".
@task(
    "all",
    "run every gate, as CI does",
    section="Python",
    layer="python",
    needs=("fmt", "deps", "test", "docs-coverage", "security", "license", "typecheck", "rhiza-test"),
)
def all_(cfg: Config) -> None:
    """Aggregate. The body is empty because ``needs`` *is* the definition.

    python.mk's ``all`` named four gates that lived in the optional ``tests`` bundle, so a
    project syncing ``core + python-core`` without it had an ``all`` that could not run.
    Here an unregistered prerequisite is skipped by the runner, so the failure mode does
    not exist.

    Args:
        cfg: Unused; the prerequisites do the work.
    """
