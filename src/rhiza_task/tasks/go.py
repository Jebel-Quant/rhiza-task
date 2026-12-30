"""The Go language layer: go.mk, as tasks.

The third sibling of python.py and rust.py, with the same gate names for the same reason:
``rhiza_ci.yml`` calls ``make security`` without knowing the language, and ``book``
consumes ``_tests/`` whatever produced it.

Two differences from the Rust layer are Go's own, not this port's. There is no ``rustup``
step, because ``go.mod``'s ``go`` and ``toolchain`` directives make the go command
download a matching toolchain itself. And the helper tools are ordinary modules installed
with ``go install`` rather than cargo subcommands, so they land in a directory this module
has to name -- ``bin/``, the same one the Makefile shim provisions uv into, rather than
whatever the developer's ``GOPATH`` happens to be.
"""

from __future__ import annotations

import math
import re
import shutil

# The one call below is a fixed argument vector, and `shell=True` appears nowhere -- which is what
# bandit's B404 asks about. The reason sits here rather than on the suppression comment itself:
# bandit reads everything after that marker as a comma-separated list of test IDs, so a trailing
# explanation becomes one `Test in comment:` warning per word.
import subprocess  # nosec B404
from pathlib import Path

from ..config import Config
from ..spec import Failed, Guard, Measured, have, task
from ..uv import capture, not_started, tool
from .quality import install_hooks
from .reports import cobertura_files, cyclonedx_documents

GO_TOOLS_MODULE = Path(__file__).parent / "gotools" / "go.mod"
"""Where the versions of the Go tools are written.

A ``go.mod`` and not a tuple here, because it is the one form dependabot can raise: its
``gomod`` ecosystem reads the ``tool`` directives and opens a pull request per release.
Nothing builds this module. ``go install pkg@version`` resolves each tool on its own, so the
``// indirect`` lines are only what ``go mod tidy`` needs to keep the file valid.
"""


def _pinned_tools(manifest: str) -> tuple[str, ...]:
    """Return the ``go install`` argument of each ``tool`` directive.

    A tool is named by its package and a version by its module, so each package takes the
    version of the longest required module path that contains it.

    Args:
        manifest: The text of a ``go.mod`` with a ``tool`` block.

    Returns:
        One ``package@version`` per tool, in file order.

    Raises:
        ValueError: If there is no ``tool`` block, or no required module contains a tool.
    """
    block = re.search(r"^tool \(\n(.*?)^\)", manifest, re.MULTILINE | re.DOTALL)
    if block is None:
        msg = "no tool block in the Go tools module"
        raise ValueError(msg)
    versions = dict(re.findall(r"^\s*(?:require )?(\S+) (v\S+)", manifest, re.MULTILINE))
    specs = []
    for package in block[1].split():
        owners = [module for module in versions if f"{package}/".startswith(f"{module}/")]
        if not owners:
            msg = f"no required module provides {package}"
            raise ValueError(msg)
        specs.append(f"{package}@{versions[max(owners, key=len)]}")
    return tuple(specs)


GO_TOOLS = _pinned_tools(GO_TOOLS_MODULE.read_text(encoding="utf-8"))
"""What ``go-tools`` installs, as go.mk lists them, plus ``gocyclo``.

``gocyclo`` is the one go.mk never listed: ``complexity`` needs it (#245).

Each names an exact version (jebel-quant/rhiza#2029), for the reason ``ty_version`` in
:mod:`rhiza_task.config` gives: a tool release must not change a gate's verdict on an
unchanged repository. To add a tool, run ``go get -tool <package>@<version>`` and
``go mod tidy`` next to :data:`GO_TOOLS_MODULE`.

A bump here reaches an existing checkout too: ``go-tools`` replaces a tool in ``bin/`` that has
another version (#474).
"""

COVERAGE_PROFILE = "_tests/coverage.out"
"""Where ``go test -coverprofile`` writes, spelled with forward slashes on every OS.

Not ``Path.relative_to``: this string is an *argument to go*, not a filesystem operation,
and a backslash-separated path is a different argument. go accepts the forward-slash
spelling on Windows, and the gates run there.
"""

MANIFEST = Guard(file="go.mod", reason="no go.mod")
"""What every Go gate is guarded on: the module file, not a source folder."""

SBOM_FILE = "sbom.cdx.json"
"""Where ``sbom`` writes: the name the Python and Rust layers use, so a release attaches one path."""


@task("install", "install the toolchain and download dependencies", section="Go", layer="go", needs=("setup",))
def install(cfg: Config) -> None:
    """Download the module's dependencies and install the git hooks.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When go is absent, or a step exits non-zero.
    """
    if not have("go"):
        raise Failed(1, "go not found -- install it from https://go.dev/doc/install (or: brew install go)")

    if (cfg.root / "go.mod").is_file():
        print("[INFO] downloading dependencies")
        tool("go", "mod", "download", cwd=cfg.root)
    else:
        print("[WARN] no go.mod; skipping download")

    install_hooks(cfg)


@task("go-tools", "install the Go tools the gates need", section="Go", layer="go")
def go_tools(cfg: Config) -> None:
    """Install into the repository's ``bin/`` each tool that is not there at its pinned version.

    ``GOBIN`` rather than the developer's ``GOPATH``, so a gate never depends on what
    happens to be installed globally -- go.mk's reason, and the same directory the Makefile
    shim uses for uv.

    What is there is asked of go, which records in each binary the package and version it was
    built from. Finding a file of the right name was not enough: a checkout kept the old version
    after a pin changed, so its gates could disagree with CI's (#474). go refuses to overwrite a
    file it did not build, and says so.

    Args:
        cfg: The resolved config.
    """
    target = _bin_dir(cfg)
    target.mkdir(parents=True, exist_ok=True)
    installed = _built_from(capture("go", "version", "-m", str(target), cwd=cfg.root))
    for spec in GO_TOOLS:
        if spec in installed:
            continue
        print(f"[INFO] installing {spec}")
        tool("go", "install", spec, cwd=cfg.root, env={"GOBIN": str(target)})
    print(f"[INFO] all Go tools available in {target}")


@task(
    "test",
    "run the test suite",
    section="Go",
    layer="go",
    needs=("install",),
    guards=(MANIFEST,),
)
def test(cfg: Config) -> None:
    """Run ``go test ./...`` with the race detector and shuffled order.

    Args:
        cfg: The resolved config.
    """
    reports = cfg.root / "_tests"
    reports.mkdir(parents=True, exist_ok=True)
    tool("go", "test", "./...", *cfg.go_test_flags, *cfg.go_flags, cwd=cfg.root)


@task(
    "coverage",
    "measure coverage and write _tests/coverage.xml",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def coverage(cfg: Config) -> Measured | None:
    """Measure coverage, convert it to Cobertura, and enforce the floor.

    Three steps because Go's tooling splits them, and a fourth thing go.mk does in awk:
    ``go test`` has no ``--fail-under``, so the floor is enforced by adding up the profile.
    That is the whole reason this is a task body rather than three argument vectors.

    ``-covermode=atomic`` because the default ``set`` mode is not race-safe and ``test``
    runs a race build.

    Args:
        cfg: The resolved config.

    Returns:
        How many source files the Cobertura report covers.

    Raises:
        Failed: When coverage is below ``coverage_fail_under``, or no total can be read to
            compare with it.
    """
    reports = cfg.root / "_tests"
    (reports / "html-coverage").mkdir(parents=True, exist_ok=True)
    profile = cfg.root / COVERAGE_PROFILE
    print(f"[INFO] measuring coverage (floor: {cfg.coverage_fail_under}%)")
    tool(
        "go",
        "test",
        "./...",
        "-covermode=atomic",
        f"-coverprofile={COVERAGE_PROFILE}",
        *cfg.go_flags,
        cwd=cfg.root,
    )
    _cobertura(cfg, profile, reports / "coverage.xml")
    tool(
        "go",
        "tool",
        "cover",
        f"-html={COVERAGE_PROFILE}",
        "-o",
        "_tests/html-coverage/index.html",
        cwd=cfg.root,
    )

    total = _total_coverage(profile)
    if total is None:
        # A warning here left the gate `ok` with its floor unchecked, even under --strict (#465).
        raise Failed(1, f"could not read a total from {COVERAGE_PROFILE}, so the floor cannot be checked")
    if total < cfg.coverage_fail_under:
        # Rounded down, or 99.96 would be reported as "100.0% is below the 100% floor".
        shown = math.floor(total * 10) / 10
        raise Failed(1, f"coverage {shown:.1f}% is below the {cfg.coverage_fail_under}% floor")
    print(f"[INFO] coverage {total:.1f}% (floor: {cfg.coverage_fail_under}%)")
    return cobertura_files(reports / "coverage.xml")


@task(
    "typecheck",
    "vet and lint (the compiler already type-checks)",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def typecheck(cfg: Config) -> None:
    """Run ``go vet`` and golangci-lint.

    The go flags precede ``./...``, as in ``dist-check``: ``go vet`` stops reading flags at
    the first package pattern and takes the rest as package paths, so any configured flag
    failed the gate (#342). ``go test`` accepts either order.

    Args:
        cfg: The resolved config.
    """
    tool("go", "vet", *cfg.go_flags, "./...", cwd=cfg.root)
    tool(_tool_path(cfg, "golangci-lint"), "run", cwd=cfg.root)


@task(
    "docs-coverage",
    "fail on any undocumented exported item",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def docs_coverage(cfg: Config) -> None:
    """Run revive's ``exported`` rule over the module.

    The closest analogue of interrogate that Go has: pass/fail on a missing doc comment
    rather than a percentage, exactly as rust-core's ``-D missing_docs`` is. ``revive.toml``
    is what enables that rule and no other, so its absence is a configuration gap rather
    than something to paper over -- revive says so itself.

    Args:
        cfg: The resolved config.
    """
    tool(_tool_path(cfg, "revive"), "-config", "revive.toml", "-set_exit_status", "./...", cwd=cfg.root)


@task(
    "security",
    "scan dependencies for known vulnerabilities",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def security(cfg: Config) -> None:
    """Run govulncheck over the module.

    Args:
        cfg: The resolved config.
    """
    tool(_tool_path(cfg, "govulncheck"), "./...", cwd=cfg.root)


@task(
    "complexity",
    "fail on a function above the cyclomatic-complexity ceiling",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def complexity(cfg: Config) -> None:
    """Fail when any function's cyclomatic complexity exceeds :attr:`Config.complexity_max`.

    The Python layer's ``complexity`` with gocyclo in radon's place, so ``complexity_max``
    means the same thing in a Go module as in a Python package rather than nothing (#245).
    Both tools count cyclomatic complexity, so one number really is one ceiling. gocyclo's
    ``-over`` reports functions *strictly* above it and exits 1, which is radon's ``>``
    in the Python gate. ``vendor/`` is skipped by gocyclo itself.

    Outside ``all`` for the reason Python's is: adding a gate there would make ``all``
    reject a module it accepted before.

    Args:
        cfg: The resolved config.
    """
    tool(_tool_path(cfg, "gocyclo"), "-over", str(cfg.complexity_max), ".", cwd=cfg.root)


@task(
    "license",
    "run the licence compliance scan",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def license_(cfg: Config) -> None:
    """Run go-licenses, ignoring the module's own packages.

    ``--ignore $(go list -m)`` is the load-bearing part, and it was found by rhiza's e2e
    suite rather than by reading the tool's help: go-licenses walks the project's own
    packages alongside its dependencies, so without it a repo with no LICENSE file of its
    own fails the gate on *itself* -- which every freshly synced project is.

    A ``go.work`` workspace has several modules of its own, and ``go list -m`` prints one per
    line. go-licenses wants them separated by commas and reads only the first line otherwise,
    so a module that imported its sibling failed on it (#422).

    Args:
        cfg: The resolved config.
    """
    args = ["check", "./..."]
    if modules := capture("go", "list", "-m", cwd=cfg.root).splitlines():
        args += ["--ignore", ",".join(modules)]
    else:
        print("[WARN] could not read the module path; go-licenses may fail on the project itself")
    tool(_tool_path(cfg, "go-licenses"), *args, cwd=cfg.root)


@task(
    "deps",
    "report dependency drift",
    section="Go",
    layer="go",
    needs=("install",),
    guards=(MANIFEST,),
)
def deps(cfg: Config) -> None:
    """Run ``go mod tidy -diff``.

    Both halves of deptry's job in one command, and no tool to install: it reports what
    tidy *would* change -- an unused requirement or a missing one -- and exits non-zero.

    Args:
        cfg: The resolved config.
    """
    tool("go", "mod", "tidy", "-diff", cwd=cfg.root)


@task(
    "dist-check",
    "verify the module's dependencies and build every package",
    section="Go",
    layer="go",
    needs=("install",),
    guards=(MANIFEST,),
)
def dist_check(cfg: Config) -> Measured:
    """Check that the tagged source is what a consumer will be able to build.

    A Go release has no artifact to upload: the module proxy serves the tag itself (#1847).
    So this task writes nothing to ``dist/``. What it checks is what a consumer's
    ``go get`` will depend on -- that every downloaded module still matches ``go.sum``
    (``go mod verify``) and that every package compiles. The count is of the packages
    ``go list`` reports, so a module whose ``./...`` matches nothing is not a pass.

    The go flags precede ``./...``: go stops reading flags at the first package pattern.

    Args:
        cfg: The resolved config.

    Returns:
        How many packages the module holds.
    """
    tool("go", "mod", "verify", cwd=cfg.root)
    tool("go", "build", *cfg.go_flags, "./...", cwd=cfg.root)
    packages = capture("go", "list", *cfg.go_flags, "./...", cwd=cfg.root).splitlines()
    return Measured(len(packages), "package")


@task(
    "sbom",
    "write a CycloneDX SBOM of the module's dependency graph",
    section="Go",
    layer="go",
    needs=("install", "go-tools"),
    guards=(MANIFEST,),
)
def sbom(cfg: Config) -> Measured:
    """Run ``cyclonedx-gomod mod``, writing ``sbom.cdx.json`` at the root.

    ``mod`` rather than ``app``: a library has no main package to describe, and the module
    graph is what a consumer inherits. A stale document is removed first, so the count is
    of what this run wrote.

    Args:
        cfg: The resolved config.

    Returns:
        How many CycloneDX documents were written -- one, or zero when the tool wrote none.
    """
    target = cfg.root / SBOM_FILE
    target.unlink(missing_ok=True)
    tool(_tool_path(cfg, "cyclonedx-gomod"), "mod", "-json", "-output", SBOM_FILE, cwd=cfg.root)
    return cyclonedx_documents([target])


@task(
    "all",
    "run every gate, as CI does",
    section="Go",
    layer="go",
    needs=("fmt", "test", "docs-coverage", "security", "deps", "license", "typecheck", "rhiza-test"),
)
def all_(cfg: Config) -> None:
    """Aggregate, with go.mk's prerequisite list. The body is empty because ``needs`` is it.

    Args:
        cfg: Unused; the prerequisites do the work.
    """


def _cobertura(cfg: Config, profile: Path, target: Path) -> None:
    """Convert a Go coverage profile to Cobertura XML.

    The one recipe in the whole port that genuinely needs a pipe: gocover-cobertura reads
    stdin and writes stdout, so there is no argument vector that expresses it. Handled here
    with two file handles rather than by giving :mod:`~rhiza_task.uv` a redirection feature
    nothing else would use -- and still no shell.

    Args:
        cfg: The resolved config.
        profile: The ``go test -coverprofile`` output.
        target: Where to write the Cobertura XML.

    Raises:
        Failed: When there is no profile to convert, or the converter does not start or fails.
    """
    # `go test` passing without a profile was a traceback from the `open` below (#445).
    if not profile.is_file():
        raise Failed(1, f"go test wrote no {COVERAGE_PROFILE}")
    converter = _tool_path(cfg, "gocover-cobertura")
    print(f"[INFO] writing {target.name}")
    with profile.open("rb") as source, target.open("wb") as out:
        try:
            code = subprocess.call(  # noqa: S603  # nosec B603
                [shutil.which(converter) or converter],
                cwd=cfg.root,
                stdin=source,
                stdout=out,
            )
        except OSError as exc:
            raise not_started(converter, exc) from exc
    if code:
        raise Failed(code, "gocover-cobertura failed")


def _total_coverage(profile: Path) -> float | None:
    """Return the exact share of statements covered, or None when it cannot be read.

    Read from the profile, not from the ``total:`` line of ``go tool cover -func`` as go.mk's
    awk did: that line is rounded to one decimal, so 2503 of 2504 statements read as 100.0 and
    passed a floor of 100 (#403).

    Args:
        profile: What ``go test -coverprofile`` wrote. After the mode, each line is a block's
            position, its number of statements, and how often it ran.

    Returns:
        The percentage, or None. A module with no statements has 0, as go itself reports it.
    """
    blocks: dict[str, tuple[int, bool]] = {}
    try:
        for line in profile.read_text(encoding="utf-8").splitlines()[1:]:
            position, statements, runs = line.rsplit(maxsplit=2)
            # With `-coverpkg` a block is listed once per test binary, and counts once.
            covered = int(runs) > 0 or blocks.get(position, (0, False))[1]
            blocks[position] = (int(statements), covered)
    except (OSError, ValueError):
        return None
    total = sum(statements for statements, _ in blocks.values())
    return 100 * sum(statements for statements, covered in blocks.values() if covered) / max(total, 1)


def _built_from(report: str) -> set[str]:
    """Return what each binary was built from, spelled like :data:`GO_TOOLS`.

    Args:
        report: What ``go version -m`` prints for a folder. A file go did not build is left out.

    Returns:
        One ``package@version`` per binary.
    """
    found = re.findall(r"^\tpath\t(\S+)\n\tmod\t\S+\t(\S+)", report, re.MULTILINE)
    return {f"{package}@{version}" for package, version in found}


def _bin_dir(cfg: Config) -> Path:
    """Return the directory ``go-tools`` installs into.

    Args:
        cfg: The resolved config.

    Returns:
        ``<root>/bin``.
    """
    return cfg.root / "bin"


def _tool_path(cfg: Config, name: str) -> str:
    """Return the path of a Go tool that ``go-tools`` installed.

    Always the one in ``bin/``, as go.mk spells it. A tool of the same name on PATH used to win,
    which cost nothing while neither had a version. Now ``bin/`` holds the pinned one, and a
    gate must not depend on what else a machine has installed (#434).

    Args:
        cfg: The resolved config.
        name: The tool's binary name.

    Returns:
        The absolute path under ``bin/``.
    """
    return str(_bin_dir(cfg) / name)
