"""The Rust language layer: rust.mk, as tasks.

The gate names are python.mk's, deliberately: ``install``, ``test``, ``coverage``,
``typecheck``, ``docs-coverage``, ``security``, ``license``, ``deps``, ``all``. That is
the contract the reusable workflows and ``book`` depend on -- `rhiza_ci.yml` calls
``make typecheck`` without knowing what the repository is written in, and rust.mk's own
header says so. Only the engine differs.

Nothing here goes through uv. cargo is not a Python tool and rustup is not a uv-managed
toolchain, so the provisioning half of the make recipe has no analogue: what is left is
:func:`~rhiza_task.uv.tool`, an argument vector, and the guards.
"""

from __future__ import annotations

import json
import os
import shutil
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..config import Config
from ..spec import Failed, Guard, Measured, Skip, have, task
from ..uv import capture, tool
from .dist import DIST_FOLDER
from .quality import install_hooks
from .reports import cobertura_files, cyclonedx_documents

CARGO_BINSTALL = "cargo-binstall@1.31.0"
"""What installs :data:`CARGO_TOOLS`, pinned like them."""

CARGO_TOOLS = (
    "cargo-nextest@0.9.155",
    "cargo-llvm-cov@0.9.4",
    "cargo-deny@0.22.3",
    "cargo-machete@0.10.1",
    "cargo-cyclonedx@0.5.10",
)
"""The cargo subcommands the gates need, in rust.mk's order, each at an exact version.

Exact because a tool release can change a gate's verdict on an unchanged crate (#463). No
ecosystem dependabot has reads a version out of a Python tuple, so a bump is made by hand;
``.github/dependabot.yml`` lists it with the other manual pins.

A named tuple rather than a literal in the recipe, for the reason
:data:`~rhiza_task.tasks.python.PYTEST_WITHS` is one: what a gate provisions is part of
its contract, and this is the only place CI can assert on it. ``cargo-cyclonedx`` is the
one the gates do not use: ``sbom`` does, at release time, and installing it with the rest
costs one prebuilt binary rather than a second provisioning path.
"""

SBOM_STEM = "sbom.cdx"
"""What ``cargo cyclonedx --override-filename`` is given; it appends ``.json`` itself.

The same name the Python layer's SBOM has, so the release workflow attaches one path in
every layer -- the root package's, in a workspace with one.
"""

NEXTEST_NO_TESTS = 4
"""nextest's exit status when no test was selected."""

MANIFEST = Guard(file="Cargo.toml", reason="no Cargo.toml")
"""What every Rust gate is guarded on.

A file rather than a folder: cargo finds ``src/`` itself from the manifest, and a crate
that renames it is still a crate. This is the flat analogue of python.mk's
``if [ -d ${SOURCE_FOLDER} ]``.
"""


@task("install", "install the toolchain and fetch dependencies", section="Rust", layer="rust", needs=("setup",))
def install(cfg: Config) -> None:
    """Materialise the pinned toolchain, fetch dependencies, install the git hooks.

    ``rustup show`` is what materialises ``rust-toolchain.toml``'s channel and components,
    because rustup installs a pinned toolchain lazily -- so this is a provisioning step
    despite reading like a query.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When rustup is absent, or a step exits non-zero.
    """
    if not have("rustup"):
        raise Failed(1, "rustup not found -- install it from https://rustup.rs (or: brew install rustup)")

    if (cfg.root / "rust-toolchain.toml").is_file():
        print("[INFO] installing the toolchain pinned in rust-toolchain.toml")
        tool("rustup", "show", cwd=cfg.root)
    else:
        print("[WARN] no rust-toolchain.toml; using the active default toolchain")

    if (cfg.root / "Cargo.toml").is_file():
        # --locked first, unlocked as a fallback: rust.mk's `|| $(CARGO) fetch`, which
        # exists because a crate without a committed Cargo.lock is legitimate.
        if tool("cargo", "fetch", "--locked", cwd=cfg.root, check=False):
            tool("cargo", "fetch", cwd=cfg.root)
    else:
        print("[WARN] no Cargo.toml; skipping fetch")

    install_hooks(cfg)


@task("cargo-tools", "install the cargo subcommands the gates need", section="Rust", layer="rust")
def cargo_tools(cfg: Config) -> None:
    """Install the cargo subcommands at their pinned versions, via cargo-binstall.

    binstall fetches a prebuilt binary where the project publishes one and falls back to a
    source build, which is the difference between seconds and minutes on CI.

    The one subtlety, carried over from rust.mk rather than rediscovered: ``cargo install``
    puts binaries in ``$CARGO_HOME/bin``, which is *not* necessarily on PATH --
    ``brew install rustup`` leaves the shims in Homebrew's bin and never links
    ``~/.cargo/bin``. cargo resolves ``cargo <sub>`` by searching that directory as well as
    PATH, so the gates work either way; what does not work is a bare ``command -v
    cargo-binstall``. So its presence is probed in both places, and it is invoked as a cargo
    subcommand.

    The tools themselves are not probed. binstall compares each pin with cargo's own record of
    what it installed: it skips a match without using the network, and replaces any other
    version (#463). A copy that something else installed, such as Homebrew, is not in that
    record, so the pinned one is installed beside it.

    Args:
        cfg: The resolved config.
    """
    if not have("cargo-binstall") and not (_cargo_bin() / "cargo-binstall").exists():
        print("[INFO] installing cargo-binstall")
        tool("cargo", "install", CARGO_BINSTALL, "--locked", cwd=cfg.root)
    tool("cargo", "binstall", "--no-confirm", "--locked", CARGO_BINSTALL, *CARGO_TOOLS, cwd=cfg.root)


@task(
    "test",
    "run the test suite with nextest, then the doctests",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def test(cfg: Config) -> None:
    """Run ``cargo nextest`` over all targets, then ``cargo test --doc``.

    Both, not either: nextest does not run doctests, and a doctest is a real test. This is
    the Rust analogue of the retry loop in python.mk being the interesting part of ``test``
    -- here the interesting part is that one command is not enough.

    The second one is left out where there is nothing for it to run. cargo refuses ``--doc``
    for a package with no library, so a crate that is only a binary, which is what ``cargo
    init`` creates, could never pass this gate (#359).

    The other way round, a library tested by doctests alone passes: nextest, which does not
    see them, fails it for having no tests (#404). A crate with neither still fails.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When nextest fails, or finds no test and there is no doctest either.
    """
    reports = cfg.root / "_tests"
    reports.mkdir(parents=True, exist_ok=True)
    code = tool("cargo", "nextest", "run", "--all-targets", *cfg.cargo_flags, cwd=cfg.root, check=False)
    if code and not (code == NEXTEST_NO_TESTS and _lists_doctests(cfg)):
        raise Failed(code, "cargo nextest failed")
    if not _has_doctests(cfg):
        print("[INFO] no library target with doctests; skipping them")
        return
    print("[INFO] running doctests")
    tool("cargo", "test", "--doc", *cfg.cargo_flags, cwd=cfg.root)


@task(
    "coverage",
    "measure coverage and write _tests/coverage.xml",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def coverage(cfg: Config) -> Measured | None:
    """Measure coverage with cargo-llvm-cov, enforcing the same floor the Python layer has.

    Cobertura XML at exactly ``_tests/coverage.xml``, which is not a detail: it is the path
    book.mk's badge step reads, so a Rust project gets a measured coverage badge on its
    docs site for the same reason a Python one does.

    Args:
        cfg: The resolved config.

    Returns:
        How many source files the Cobertura report covers.
    """
    (cfg.root / "_tests" / "html-coverage").mkdir(parents=True, exist_ok=True)
    # Stale data first: a report left by an earlier run would be counted as this one's.
    (cfg.root / "_tests" / "coverage.xml").unlink(missing_ok=True)
    print(f"[INFO] measuring coverage (floor: {cfg.coverage_fail_under}%)")
    tool(
        "cargo",
        "llvm-cov",
        "nextest",
        "--all-targets",
        *cfg.cargo_flags,
        "--fail-under-lines",
        str(cfg.coverage_fail_under),
        "--cobertura",
        "--output-path",
        "_tests/coverage.xml",
        cwd=cfg.root,
    )
    tool(
        "cargo",
        "llvm-cov",
        "report",
        *_report_flags(cfg.cargo_flags),
        "--html",
        "--output-dir",
        "_tests/html-coverage",
        cwd=cfg.root,
    )
    return cobertura_files(cfg.root / "_tests" / "coverage.xml")


@task(
    "typecheck",
    "lint with clippy, warnings as errors",
    section="Rust",
    layer="rust",
    needs=("install",),
    guards=(MANIFEST,),
)
def typecheck(cfg: Config) -> None:
    """Run clippy over all targets with warnings denied.

    rustc already type-checks, so the parity entry for ``typecheck`` is the lint that
    catches what compiling does not -- the same relationship ``go vet`` has to the Go
    compiler.

    Args:
        cfg: The resolved config.
    """
    tool("cargo", "clippy", "--all-targets", *cfg.cargo_flags, "--", "-D", "warnings", cwd=cfg.root)


CLIPPY_CONF_FOLDER = "_tests/clippy"
"""Where ``complexity`` writes the ``clippy.toml`` it points ``CLIPPY_CONF_DIR`` at.

Under ``_tests/`` -- the build-output folder every layer writes reports into -- rather than
the crate root, so the gate never edits a file the consumer tracks."""

CLIPPY_CONFIGS = ("clippy.toml", ".clippy.toml")
"""The two names clippy reads its configuration from, in its own order of preference."""

COGNITIVE_KEY = "cognitive-complexity-threshold"


@task(
    "complexity",
    "fail on a function above the cognitive-complexity ceiling",
    section="Rust",
    layer="rust",
    needs=("install",),
    guards=(MANIFEST,),
)
def complexity(cfg: Config) -> None:
    """Fail when any function's cognitive complexity exceeds :attr:`Config.complexity_max`.

    clippy's ``cognitive_complexity`` is a *nursery* lint, allowed by default, so ``-D``
    names it explicitly. It is cognitive rather than cyclomatic complexity -- Rust has no
    maintained cyclomatic tool -- so the same ``complexity_max`` is the same *ceiling*
    across the layers rather than the same measurement, which is why the Python and Go
    gates' descriptions say cyclomatic and this one does not (#245).

    **The threshold reaches clippy through the environment.** clippy has no command-line
    flag and no variable for it; it reads ``cognitive-complexity-threshold`` from a
    ``clippy.toml``, and ``CLIPPY_CONF_DIR`` says which directory that file is in. So the
    task writes one under :data:`CLIPPY_CONF_FOLDER` and points the variable there, rather
    than writing into the crate. Changing only that file is enough for cargo to re-run
    clippy -- a cached pass under the old threshold is not served.

    ``CLIPPY_CONF_DIR`` *replaces* the crate's own ``clippy.toml`` rather than layering over
    it, so the written file is a copy of the crate's with the threshold added; see
    :func:`_clippy_conf`. Outside ``all`` for the reason Python's ``complexity`` is.

    Args:
        cfg: The resolved config.
    """
    folder = cfg.root / CLIPPY_CONF_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "clippy.toml").write_text(_clippy_conf(cfg), encoding="utf-8")
    tool(
        "cargo",
        "clippy",
        "--all-targets",
        *cfg.cargo_flags,
        "--",
        "-D",
        "clippy::cognitive_complexity",
        cwd=cfg.root,
        env={"CLIPPY_CONF_DIR": str(folder)},
    )


def _clippy_conf(cfg: Config) -> str:
    """Return the crate's clippy configuration with the complexity ceiling added.

    The threshold line goes *first*, because a top-level key after a ``[table]`` header
    would belong to that table. A crate whose own file already sets the key keeps its
    value: that is an explicit statement in the tool's own config, honoured the way
    ``security`` honours a repository's ``.bandit``, and reported so the gap between it and
    ``complexity_max`` is visible rather than silent.

    Args:
        cfg: The resolved config.

    Returns:
        The text of the ``clippy.toml`` to point ``CLIPPY_CONF_DIR`` at.
    """
    threshold = f"{COGNITIVE_KEY} = {cfg.complexity_max}\n"
    own = next((cfg.root / name for name in CLIPPY_CONFIGS if (cfg.root / name).is_file()), None)
    if own is None:
        return threshold
    text = own.read_text(encoding="utf-8")
    if COGNITIVE_KEY in tomllib.loads(text):
        print(f"[INFO] {own.name} sets {COGNITIVE_KEY}; it wins over complexity_max ({cfg.complexity_max})")
        return text
    return threshold + text


@task(
    "docs-coverage",
    "fail on any undocumented public item",
    section="Rust",
    layer="rust",
    needs=("install",),
    guards=(MANIFEST,),
)
def docs_coverage(cfg: Config) -> None:
    """Build the docs with ``missing_docs`` denied.

    interrogate's 100% floor expressed in rustdoc's own terms: pass/fail on an undocumented
    public item rather than a percentage, because rustdoc has no percentage to report.

    Args:
        cfg: The resolved config.
    """
    tool(
        "cargo",
        "doc",
        "--no-deps",
        *cfg.cargo_flags,
        cwd=cfg.root,
        env={"RUSTDOCFLAGS": "-D missing_docs -D rustdoc::broken_intra_doc_links"},
    )


@task(
    "security",
    "scan dependencies for known advisories",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def security(cfg: Config) -> None:
    """Run ``cargo deny check advisories``.

    Args:
        cfg: The resolved config.
    """
    tool("cargo", "deny", "check", "advisories", cwd=cfg.root)


@task(
    "license",
    "run the licence compliance scan",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def license_(cfg: Config) -> None:
    """Run ``cargo deny check licenses``.

    The allow-list lives in ``deny.toml`` rather than in this argument vector, which is why
    ``license_fail_on`` -- pip-licenses' flag, and Python-only -- does not appear here. No
    guard on that file: cargo-deny falls back to its own defaults and says so, and a gate
    that skipped instead would be the "green gate measuring nothing" this port exists to
    stop shipping.

    Args:
        cfg: The resolved config.
    """
    tool("cargo", "deny", "check", "licenses", cwd=cfg.root)


@task(
    "deps",
    "report unused dependencies",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def deps(cfg: Config) -> None:
    """Run cargo-machete, the deptry analogue.

    Args:
        cfg: The resolved config.
    """
    tool("cargo", "machete", cwd=cfg.root)


@task(
    "dist-check",
    "package each publishable crate into dist/, and check its licence metadata",
    section="Rust",
    layer="rust",
    needs=("install",),
    guards=(MANIFEST,),
)
def dist_check(cfg: Config) -> Measured:
    """Package every publishable crate and leave the ``.crate`` files in ``dist/``.

    The Rust half of the release contract the Python layer's ``dist-check`` set (#1847):
    build here, check what was built, and leave ``dist/`` holding exactly what passed, so
    the release uploads -- and, when it publishes, publishes -- the files this validated.

    ``cargo package`` is the build, and it is a check in its own right: it compiles the
    crate *from the packaged tarball*, which catches a file the build needs that
    ``include``/``exclude`` left out. On top of it, a crate must declare ``license`` or
    ``license-file`` -- crates.io refuses one that does neither, and that refusal would
    otherwise arrive as the last step of a release that already tagged.

    A crate with ``publish = false`` is skipped: it is not released, and packaging it
    would fail on a path dependency for no gain. ``--locked`` only when ``Cargo.lock`` is
    committed, because a library without one is legitimate and ``--locked`` would refuse
    to create it.

    Args:
        cfg: The resolved config.

    Returns:
        How many crates were packaged.

    Raises:
        Skip: When every package sets ``publish = false``.
        Failed: When metadata cannot be read, a crate has no licence, or a package that
            should have been written is missing.
    """
    metadata = _metadata(cfg)
    packages = _publishable(metadata)

    dist = cfg.root / DIST_FOLDER
    dist.mkdir(parents=True, exist_ok=True)
    for stale in dist.glob("*.crate"):
        stale.unlink()
    flags = _package_flags(cfg.cargo_flags, locked=(cfg.root / "Cargo.lock").is_file())
    selected = [arg for p in packages for arg in ("-p", p["name"])]
    tool("cargo", "package", *selected, *flags, cwd=cfg.root)

    built = Path(metadata["target_directory"]) / "package"
    missing = []
    for p in packages:
        crate = built / f"{p['name']}-{p['version']}.crate"
        if crate.is_file():
            shutil.copy2(crate, dist / crate.name)
            print(f"[INFO] {crate.name}: license {p.get('license') or p.get('license_file')}")
        else:
            missing.append(crate.name)
    if missing:
        raise Failed(1, f"cargo package did not write {', '.join(missing)}")
    return Measured(len(packages), "crate")


@task(
    "sbom",
    "write a CycloneDX SBOM of each package's dependency graph",
    section="Rust",
    layer="rust",
    needs=("install", "cargo-tools"),
    guards=(MANIFEST,),
)
def sbom(cfg: Config) -> Measured:
    """Run cargo-cyclonedx, writing ``sbom.cdx.json`` next to each package's manifest.

    Stale documents are removed first, so the count is of what this run wrote.

    Args:
        cfg: The resolved config.

    Returns:
        How many CycloneDX documents were written.

    Raises:
        Failed: When metadata cannot be read.
    """
    targets = [Path(p["manifest_path"]).parent / f"{SBOM_STEM}.json" for p in _metadata(cfg)["packages"]]
    for target in targets:
        target.unlink(missing_ok=True)
    tool("cargo", "cyclonedx", "--format", "json", "--override-filename", SBOM_STEM, cwd=cfg.root)
    return cyclonedx_documents(targets)


@task(
    "all",
    "run every gate, as CI does",
    section="Rust",
    layer="rust",
    needs=("fmt", "test", "docs-coverage", "security", "deps", "license", "typecheck", "rhiza-test"),
)
def all_(cfg: Config) -> None:
    """Aggregate, with rust.mk's prerequisite list. The body is empty because ``needs`` is it.

    Args:
        cfg: Unused; the prerequisites do the work.
    """


def _report_flags(flags: Sequence[str]) -> list[str]:
    """Return the ``cargo_flags`` that ``cargo llvm-cov report`` needs.

    The report reads what the measuring run built, so it has to be told where that is: a
    ``--release`` or ``--target`` build has its own folder under ``target/``, and without the
    flag the report looked in the debug one and failed (#349). The rest select what to
    compile, which a report does not do, and some of them it rejects.

    Args:
        flags: The configured ``cargo_flags``.

    Returns:
        The profile and target flags among them, in order.
    """
    kept: list[str] = []
    for position, flag in enumerate(flags):
        if flag in ("--release", "-r") or flag.startswith("--target="):
            kept.append(flag)
        elif flag == "--target":
            kept += flags[position : position + 2]
    return kept


def _package_flags(flags: Sequence[str], locked: bool) -> list[str]:
    """Return the ``cargo_flags`` to pass to ``cargo package``, with ``--locked`` at most once.

    ``cargo package`` takes no profile, so ``--release`` is left out: the ``.crate`` holds
    source, and is the same file either way. cargo also refuses a repeated ``--locked``, which
    is what a repository that sets it for every command used to get (#349).

    The flags that select packages are left out too, because ``dist-check`` selects them itself:
    ``--workspace`` won over its ``-p`` and packaged the ``publish = false`` members as well,
    which failed (#433). ``--exclude`` goes with it, since cargo refuses it on its own.

    Args:
        flags: The configured ``cargo_flags``.
        locked: Whether to add ``--locked``, because there is a ``Cargo.lock`` to hold to.

    Returns:
        The flags to pass.
    """
    kept = [
        flag
        for before, flag in zip(("", *flags), flags, strict=False)
        if flag not in ("--release", "-r", "--workspace", "--all", "--exclude")
        and not flag.startswith("--exclude=")
        and before != "--exclude"
    ]
    return ["--locked", *kept] if locked and "--locked" not in kept else kept


def _lists_doctests(cfg: Config) -> bool:
    """Say whether there is at least one doctest, by asking cargo to list them.

    Unlike :func:`_has_doctests`, which says whether cargo would look for any: every library
    answers yes to that.

    Args:
        cfg: The resolved config.

    Returns:
        True when cargo lists one. False when it lists none, or refuses for want of a library.
    """
    listing = capture("cargo", "test", "--doc", *cfg.cargo_flags, "--", "--list", cwd=cfg.root)
    return any(line.endswith(": test") for line in listing.splitlines())


def _has_doctests(cfg: Config) -> bool:
    """Say whether ``cargo test --doc`` has a target to run in the packages it would select.

    cargo's own answer, through each target's ``doctest`` field, rather than a look for
    ``src/lib.rs``, which a manifest can rename. Without a selection flag cargo tests the
    workspace's default members only, so a library elsewhere in the workspace does not count:
    a root package that is a binary fails there however many libraries sit beside it.

    ``-p`` is not resolved to a package: with any selection flag every package is considered,
    so naming a binary-only one there still reaches cargo, which says so itself.

    Args:
        cfg: The resolved config.

    Returns:
        True when at least one selected target has doctests enabled.
    """
    metadata = _metadata(cfg)
    packages = metadata["packages"]
    # Absent before cargo 1.71, where every package is the closest answer available.
    defaults = metadata.get("workspace_default_members")
    selecting = any(f in ("--workspace", "--all") or f.startswith(("-p", "--package")) for f in cfg.cargo_flags)
    if defaults is not None and not selecting:
        packages = [p for p in packages if p["id"] in defaults]
    return any(target.get("doctest") for p in packages for target in p["targets"])


def _publishable(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the packages a release ships, refusing any crates.io would refuse.

    Args:
        metadata: ``cargo metadata`` output.

    Returns:
        Every package not marked ``publish = false`` (cargo reports that as ``[]``).

    Raises:
        Skip: When there is none.
        Failed: When one declares neither ``license`` nor ``license-file``.
    """
    packages = [p for p in metadata["packages"] if p.get("publish") != []]
    if not packages:
        raise Skip("every package sets publish = false: nothing is released")
    unlicensed = [p["name"] for p in packages if not p.get("license") and not p.get("license_file")]
    if unlicensed:
        raise Failed(1, f"no license or license-file in: {', '.join(unlicensed)} -- crates.io refuses such a crate")
    return packages


def _metadata(cfg: Config) -> dict[str, Any]:
    """Return ``cargo metadata --no-deps`` for the workspace.

    Args:
        cfg: The resolved config.

    Returns:
        The decoded metadata: ``packages`` and ``target_directory`` are what is read.

    Raises:
        Failed: When cargo printed nothing, or something that is not metadata.
    """
    text = capture("cargo", "metadata", "--no-deps", "--format-version", "1", cwd=cfg.root)
    try:
        metadata = json.loads(text)
    except ValueError:
        metadata = None
    if not isinstance(metadata, dict) or "packages" not in metadata:
        raise Failed(1, "cargo metadata failed; cannot tell which packages the workspace holds")
    return metadata


def _cargo_bin() -> Path:
    """Return the directory ``cargo install`` writes to.

    The two variables cargo itself reads, in the order cargo reads them, then its default.
    Resolved here rather than assumed, because the whole point of the probe is that this
    directory is often not on PATH.

    Returns:
        The cargo binary directory.
    """
    root = os.environ.get("CARGO_INSTALL_ROOT") or os.environ.get("CARGO_HOME") or (Path.home() / ".cargo")
    return Path(root) / "bin"
