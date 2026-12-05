"""The language-neutral gates: quality.mk and bootstrap.mk's ``clean``.

Nothing here needs to know how the project declares its dependencies, which is why the
template made ``core`` rather than a language layer own them.

The interesting one is ``rhiza-test``. quality.mk runs ``pytest .rhiza/tests`` -- a folder
synced from the template -- and prints a WARN and exits 0 when the folder is absent. Since
that folder was replaced by the ``pytest-rhiza`` distribution, consumers who excluded it
got a green gate measuring nothing, and jointview carries a 60-line Makefile override to
fix that for itself. Here the plugin *is* the implementation, so the override is not
needed and the silent-pass branch does not exist.

``docs-examples`` is registered here and implemented in :mod:`rhiza_task.tasks.fences`.
The split is worth knowing rather than discovering: the checker had grown to two thirds of
this module and pulled its maintainability index from 62 to 36, at which point the docstring
above described half a file. The task keeps the argument for *why* the gate exists, which is
what a reader looking for a gate wants; that module holds the argument for how it checks.
"""

from __future__ import annotations

import re
import shutil

# The hook-path probe below is a fixed argument vector, with no shell -- which is what bandit's
# B404 asks about. The reason sits here rather than on the suppression comment itself: bandit
# reads everything after that marker as a comma-separated list of test IDs, so a trailing
# explanation becomes one `Test in comment:` warning per word.
import subprocess  # nosec B404
import tomllib
from pathlib import Path

from ..config import Config
from ..spec import Guard, Skip, task
from ..uv import tool, uv_run, uvx
from . import fences

TODO_PATTERN = re.compile(r"\b(TODO|FIXME|HACK):")
TODO_SUFFIXES = frozenset({".py", ".mk", ".sh", ".md", ".yml", ".yaml", ".toml", ".rs", ".go"})
TODO_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        ".tox",
        "build",
        "dist",
        "_book",
        "_tests",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
    }
)

PYTHON_SOURCE = Guard("source_folder", glob="*.py")
"""The guard every gate scanning ``source_folder`` for Python shares (#236).

It carries a ``glob`` because the folder existing is not the thing those gates need: a
``source_folder`` that exists but holds no ``*.py`` -- an empty scaffold, or a setting that
points at ``docs/`` by mistake -- satisfied a folder-only guard, and the gate then ran
against nothing and reported ``ok``. ``--strict`` turns a :class:`Skip` into a failure and
cannot touch a success, so the hole has to close at the guard, where the run becomes a skip
saying ``no *.py below 'src'``. ``Guard.check`` matches with ``rglob``, so ``*.py`` is
already recursive and a package nested at any depth satisfies it.

It lives here rather than in ``python.py`` because ``semgrep`` uses it too, and the sibling
import runs from ``python.py`` to this module, never back. ``semgrep`` is language-neutral
by registration but not by rule set: every rule in rhiza's ``.rhiza/semgrep.yml`` declares
``languages: [python]``, so a tree with no Python is one those rules measure nothing in.
"""

TAG_VERSION_CHECK = "test_latest_tag_matches_pyproject_version"
"""pytest-rhiza's assertion that the newest tag equals the declared version.

Correct about a released tree and **false by construction during a release**, which is the
window :func:`_release_pending` exists to detect. A repository cannot satisfy it between the
version bump and the tag: the bump is what the release PR contains, and the tag is cut from
that PR's merge commit, so for the length of the PR the declared version is ahead of every
tag that exists.

What that costs is a red ``rhiza-task all`` on the releaser's own machine for the length of the
release, which is where it was hit while cutting v1.1.0.

**It costs nothing in CI, and the note this replaces claimed otherwise.** ci.yml's checkout sets
no ``fetch-depth`` and no ``fetch-tags``, so no CI job has any tags at all and this check already
skips there -- ``No version tags found in repository``. The required ``gates`` job was therefore
never blocked by it, and the assertion that v1.0.0's release PR had been merged red was inferred
from a local run rather than read off a CI one. Both claims were wrong, and they were wrong in
the direction that made this change look more necessary than it is. Recorded rather than quietly
deleted, because the overstatement shipped. See #115.
"""

CLEAN_ARTIFACTS = ("dist", "build", ".coverage", ".pytest_cache", ".benchmarks", "_tests", "_book")


@task("fmt", "run the pre-commit hooks over all files", section="Quality")
def fmt(cfg: Config) -> None:
    """Run every configured hook via prek.

    ``--config`` is not decoration. By default prek treats every directory below the root
    holding a ``.pre-commit-config.yaml`` as a separate project and runs each one's hooks
    -- useful in a monorepo, wrong in rhiza's own repo where three bundles ship one as
    template content. Naming the config disables that discovery, so ``fmt`` means "this
    repo's config, once". A consumer wanting the monorepo behaviour drops the flag here and
    in the hook install.

    prek rather than pre-commit: a Rust reimplementation reading the same config file,
    which provisions each hook's toolchain itself. That is what removed the
    ``-p ${PYTHON_VERSION}`` this recipe used to need, and with it the coupling that made
    the language-neutral half of the template depend on a Python version being resolvable.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the project has no pre-commit config.
    """
    if not (cfg.root / ".pre-commit-config.yaml").is_file():
        raise Skip("no .pre-commit-config.yaml")
    uvx("prek", "run", "--all-files", "--config", ".pre-commit-config.yaml", cwd=cfg.root)


@task("semgrep", "run the semgrep static analysis rules", section="Quality", guards=(PYTHON_SOURCE,))
def semgrep(cfg: Config) -> None:
    """Run semgrep against the source folder with rhiza's rule set.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the rule file is absent.
    """
    rules = cfg.root / ".rhiza" / "semgrep.yml"
    if not rules.is_file():
        raise Skip("no .rhiza/semgrep.yml")
    # `--error` is what makes this a gate: without it semgrep prints its findings and exits
    # 0, so the task reported ok on any tree (#231). bundle-layer plants a finding and
    # asserts the non-zero exit, which is the half a unit test of the vector cannot see.
    uvx("semgrep", "--error", "--config", str(rules), cfg.source_folder, cwd=cfg.root)


LYCHEE_INSTALL_URL = "https://lychee.cli.rs/installation/"

HAVE_LYCHEE = Guard(tool="lychee", reason=f"lychee not found; see {LYCHEE_INSTALL_URL}")
"""lychee is a Rust binary with no PyPI distribution, so uv cannot provision it and the task
uses whichever one is on PATH. A machine without one skips with the install page, the shape
``lfs`` uses for git-lfs, rather than downloading a binary as a side effect of a task (#246)."""

LINK_DOCUMENTS = ("README.md", "CONTRIBUTING.md")
"""The top-level documents checked when present, alongside every markdown file under
``docs_folder``."""


@task("links", "check local links in the README and docs, offline", section="Quality", guards=(HAVE_LYCHEE,))
def links(cfg: Config) -> None:
    """Resolve every *local* link in the README and the docs tree with ``lychee --offline``.

    ``--offline`` is the whole design, not a speed setting. It resolves relative links and
    anchors in the tree and never touches the network, so the verdict depends only on the
    commit. A broken relative link is the fault of whoever is reading the failure. An external
    404 is somebody else's deploy, and a gate that fails for reasons its author cannot fix is
    one people learn to ignore, which is why this repository's network half stays weekly.

    It is the only gate that follows a link at all: ``docs-examples`` asks whether fences
    parse and markdownlint whether the markdown is well-formed. ``ci.yml``'s ``links`` job
    runs this task rather than restating its arguments, so a contributor's pre-push run and
    CI are one command (#246). It stays out of ``all``: adding it there would make ``all``
    reject trees it used to accept.

    The docs glob is passed to lychee unexpanded, since there is no shell here to expand it,
    and lychee expands globs itself.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When there is no README, CONTRIBUTING or docs folder to check.
    """
    inputs = [name for name in LINK_DOCUMENTS if (cfg.root / name).is_file()]
    if cfg.path("docs_folder").is_dir():
        inputs.append(f"{cfg.docs_folder}/**/*.md")
    if not inputs:
        raise Skip("no README.md, CONTRIBUTING.md or docs folder to check")
    tool("lychee", "--offline", "--no-progress", *inputs, cwd=cfg.root)


@task("rhiza-test", "run the rhiza repository checks", section="Quality", needs=("install",))
def rhiza_test(cfg: Config) -> None:
    """Run the ``pytest-rhiza`` checks against this repository.

    The check modules are enumerated rather than globbed: pytest-rhiza ships the Rust and
    Go modules in the same distribution, so ``--pyargs pytest_rhiza.checks`` would collect
    checks that cannot pass on a Python project. See
    :data:`~rhiza_task.config.DEFAULT_RHIZA_CHECKS`.

    ``install`` is a prerequisite because the docstring check imports the project's own
    packages to run their doctests, which needs the dependencies present.

    ``RHIZA_DOCTEST_FOLDERS`` is what tells ``test_docstrings`` where to look, and it has
    to be passed: the check falls back to ``SOURCE_FOLDER`` in ``.rhiza/.env`` and then to
    a literal ``src``, so a repo whose Python lives anywhere else got
    ``SKIPPED  No doctest folder found (looked for: src)`` and a **green** gate -- the
    doctests went unchecked with nothing failing to say so. ``.rhiza/.env`` cannot cover
    for it either: since rhiza stopped shipping ``.rhiza/.gitignore``, whose only content
    was the ``!.env`` negation, that file is gitignored and a CI checkout never has one.
    ``quality.mk`` exported the variable from ``DOCSTRING_FOLDERS``; this is that export.

    One check is dropped while a release is in flight. :data:`TAG_VERSION_CHECK` asserts that
    the newest tag equals the declared version, which a repository cannot satisfy between its
    version bump and its tag -- so ``rhiza-task all``, which a developer runs before pushing,
    went red for the length of a release. :func:`_release_pending` detects the window from the
    repository's own state, so nothing has to be passed in and the check returns by itself once
    the tag exists. It is a *local* improvement only: CI has no tags, so this check skips there
    regardless -- see that constant's own note.

    The pin the checks are provisioned from is :func:`_provider`'s answer rather than the
    setting itself, so a repository can spell "resolve them from my own environment".

    Args:
        cfg: The resolved config.
    """
    # `-k`, not `--deselect`: a deselect needs the collected node id, and under `--pyargs` that
    # is the *installed* package's file path inside the uv cache -- a string this task would
    # have to reconstruct and that changes with the pin. Matching on the test's name needs
    # neither.
    #
    # Announced on stdout rather than passed over silently. A relaxed gate that says nothing is
    # how a real mismatch would hide behind this, and the whole argument for relaxing it is
    # that a permanently-red required check is worse than a visibly narrower one.
    selection: tuple[str, ...] = ()
    if _release_pending(cfg):
        print(f"[INFO] release in flight: the declared version leads every tag, so {TAG_VERSION_CHECK} is deselected")
        selection = ("-k", f"not {TAG_VERSION_CHECK}")

    uv_run(
        "pytest",
        "--pyargs",
        *cfg.rhiza_checks,
        *selection,
        cwd=cfg.root,
        withs=_provider(cfg),
        env={"RHIZA_DOCTEST_FOLDERS": cfg.source_folder},
    )


@task(
    "test-pyproject",
    "run the pyproject.toml structure checks, verbosely",
    section="Quality",
    layer="python",
    needs=("install",),
)
def test_pyproject(cfg: Config) -> None:
    """Run just the pyproject check, with full reporting.

    A narrower, louder view of one module that ``rhiza-test`` also runs -- kept because it
    is what you want when that check is the thing you are fixing. The reporting flags are
    python.mk's verbatim, and the provider is :func:`_provider`'s, so the two gates agree on
    where the checks come from.

    Args:
        cfg: The resolved config.
    """
    uv_run(
        "pytest",
        "--pyargs",
        "pytest_rhiza.checks.test_pyproject",
        "-v",
        "--tb=long",
        "--showlocals",
        "-rA",
        "--durations=0",
        "--no-header",
        cwd=cfg.root,
        withs=_provider(cfg),
    )


@task("todos", "list every TODO, FIXME and HACK comment", section="Quality")
def todos(cfg: Config) -> None:
    """Report TODO/FIXME/HACK comments with file and line.

    quality.mk implements this as ``find -print0 | xargs -0 grep -nHE | grep -v | awk``,
    with a ``grep -v "make todos"`` filter to stop the recipe matching itself. Reading the
    files directly needs no such filter and no shell.

    Args:
        cfg: The resolved config.
    """
    hits = 0
    for path in sorted(_walk(cfg.root)):
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            # Skip, not fail: a file the gate cannot open is not a TODO, and one unreadable
            # path in a tree must not cost the report every hit after it. `errors="replace"`
            # already absorbs undecodable *bytes*, so what reaches here is the file that
            # could not be opened at all -- a permission bit, a dangling symlink, a name the
            # OS accepted and cannot serve.
            continue
        for number, line in enumerate(lines, start=1):
            if TODO_PATTERN.search(line):
                # as_posix, not str: this is report output a reader copies into a grep or an
                # editor's go-to-file, so the separator must not depend on the OS that ran
                # the gate. The paths are repo-relative and never touch the filesystem again.
                rel = path.relative_to(cfg.root).as_posix()
                print(f"{rel}:{number}: {line.strip()}")
                hits += 1
    print(f"\n[INFO] {hits} item(s) found.")


@task(
    "docs-examples",
    "check the fenced examples in the docs tree",
    section="Quality",
    needs=("install",),
    guards=(Guard("docs_folder"),),
)
def docs_examples(cfg: Config) -> None:
    """Parse every checkable fence under the docs folder, and diff the executed ones.

    The gap this closes: ``docs-coverage`` asks whether a docstring *exists* and
    markdownlint asks whether the markdown is *well-formed*. Neither asks whether what the
    documentation **claims** is still true, and a stale command keeps rendering perfectly --
    so the reader who finds out is a newcomer, at the worst moment. ``README.md`` was already
    covered, by pytest-rhiza's ``test_readme_validation`` under :func:`rhiza_test`; the docs
    tree had nothing, and it is the larger half.

    Not a second check of ``README.md``, deliberately: that file is pytest-rhiza's subject,
    and counting one verdict twice would make two gates report one fact.

    Which languages are checked, how, and why two of them can go unavailable on a working
    machine all live in :mod:`rhiza_task.tasks.fences`, which holds the checker. This is the
    registration and the argument for the gate; that module is the implementation.

    ``install`` is a prerequisite because the executed half imports the project's own
    packages, exactly as :func:`rhiza_test`'s docstring check does.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the tree holds no checkable fence, so nothing was measured. A docs tree
            documenting nothing runnable would otherwise score a silent pass, which is the
            failure this gate exists to make visible.
        Failed: When at least one example is broken or stale.
    """
    fences.check(cfg)


@task("clean", "remove build artifacts and stale local branches", section="Dev")
def clean(cfg: Config) -> None:
    """Remove ignored files, build artifacts, and local branches whose remote is gone.

    ``.env`` files are preserved: they hold local configuration that is expensive to
    reconstruct and is not an artifact.

    Args:
        cfg: The resolved config.
    """
    git = shutil.which("git") or "git"
    _git(git, ["clean", "-d", "-X", "-f", "-e", "!.env", "-e", "!.env.*"], cfg.root)

    for name in CLEAN_ARTIFACTS:
        target = cfg.root / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink(missing_ok=True)
    for egg in cfg.root.glob("*.egg-info"):
        shutil.rmtree(egg, ignore_errors=True)

    print("[INFO] removing local branches with no remote counterpart")
    _git(git, ["fetch", "--prune"], cfg.root)
    listing = _git(git, ["branch", "-vv"], cfg.root, capture=True)
    for line in listing.splitlines():
        # A leading * or + marks the current or a worktree-checked-out branch; neither can
        # be deleted, and attempting it is how the make recipe's xargs used to fail.
        if ": gone]" in line and not line.startswith(("*", "+")):
            branch = line.strip().split()[0]
            _git(git, ["branch", "-D", branch], cfg.root)


def _provider(cfg: Config) -> tuple[str, ...]:
    """Return the ``--with`` arguments that provide pytest-rhiza, or nothing at all.

    :attr:`~rhiza_task.config.Config.pytest_rhiza` is pinned by default, which is right for
    a consumer: a gate should run the assertions of a known release rather than whatever the
    checks repository's HEAD says today. **Empty means the opposite** -- omit ``--with``
    entirely and let ``uv run`` resolve pytest-rhiza from the project environment, which is
    how a repository tries an unreleased check against a real subject without publishing
    something first. It is a real choice rather than an absent one, so it is honoured rather
    than defaulted over.

    Spelling it needs TOML, for the reason :func:`~rhiza_task.config._from_env_file` gives
    about ``mkdocs-extra-packages``: only there does an empty value differ from an absent
    key. ``pytest-rhiza = ""`` in ``[tool.rhiza-task]`` says it; ``RHIZA_PYTEST_RHIZA=``
    cannot, and reads as unset.

    ``pytest-rhiza = "."`` is the trap to avoid rather than the shorthand to reach for: uv
    resolves it to a *cached built copy* which is not rebuilt on edit, so the checks pass
    against a stale tree while looking like they ran against the working one. Empty leaves
    the project environment to answer, which an editable install actually tracks.

    Args:
        cfg: The resolved config.

    Returns:
        The one-element pin, or an empty tuple when the setting is empty.
    """
    return (cfg.pytest_rhiza,) if cfg.pytest_rhiza.strip() else ()


def _walk(root: Path) -> list[Path]:
    """Return the files worth scanning for TODO comments.

    Args:
        root: Repository root.

    Returns:
        Matching files, with skipped directories pruned.
    """
    found: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        for entry in current.iterdir():
            if entry.is_dir():
                if entry.name not in TODO_SKIP_DIRS:
                    stack.append(entry)
            elif entry.suffix in TODO_SUFFIXES:
                found.append(entry)
    return found


def _semver(text: str) -> tuple[int, int, int] | None:
    """Parse a ``vX.Y.Z`` or ``X.Y.Z`` string into a comparable tuple.

    Tuples of ints rather than a real version type, because comparing releases is all this
    needs and ``packaging`` is not a dependency of this package -- three runtime dependencies
    is a deliberate ceiling, each one paid for by every consumer on every ``uvx`` invocation.
    A pre-release or build suffix returns None rather than sorting oddly: this is used to
    decide whether to relax a gate, so anything it cannot read confidently must leave the gate
    alone.

    Args:
        text: A tag or version string, with or without the leading ``v``.

    Returns:
        ``(major, minor, patch)``, or None when the string is not exactly that shape.
    """
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def _release_pending(cfg: Config) -> bool:
    """Report whether the declared version is ahead of every tag in the repository.

    That state is a release in flight: the version bump has been made and the tag has not been
    cut yet, which is exactly what a release PR contains and what :data:`TAG_VERSION_CHECK`
    cannot be satisfied during.

    Every uncertain answer is False -- no manifest, an unreadable one, a version or tag shape
    this cannot parse, no git, no tags at all. The gate is relaxed only on positive evidence
    that a release is underway, because the failure modes are asymmetric: relaxing it wrongly
    hides a real mismatch, while leaving it on wrongly costs one red job on a release PR, which
    is the situation being fixed and is at least visible.

    It also does not distinguish a release in flight from a bump nobody ever tagged. Nothing
    local can: the two states are identical on disk. So the trade is stated rather than hidden
    -- the *behind* direction stays gated, which is the one that shipped a wrong version before
    (v1.0.0's release commit left uv.lock at the previous version), and the *ahead* direction
    is announced on stdout by the caller rather than passed over.

    Args:
        cfg: The resolved config.

    Returns:
        True when a release looks to be in flight.
    """
    manifest = cfg.root / "pyproject.toml"
    if not manifest.is_file():
        return False
    try:
        parsed = tomllib.loads(manifest.read_text(errors="replace"))
    except tomllib.TOMLDecodeError:
        return False
    declared = _semver(str(parsed.get("project", {}).get("version", "")))
    git = shutil.which("git")
    if declared is None or git is None:
        return False
    listing = _git(git, ["tag", "--list", "v*"], cfg.root, capture=True)
    tags = [parsed_tag for parsed_tag in (_semver(line) for line in listing.split()) if parsed_tag]
    return bool(tags) and declared > max(tags)


def _git(git: str, args: list[str], cwd: Path, capture: bool = False) -> str:
    """Run a git command, tolerating failure.

    Args:
        git: The git executable.
        args: Arguments.
        cwd: Working directory.
        capture: Return stdout instead of streaming it.

    Returns:
        Captured stdout, or an empty string.
    """
    result = subprocess.run(  # noqa: S603  # nosec B603
        [git, *args],
        cwd=cwd,
        check=False,
        text=True,
        capture_output=capture,
    )
    return result.stdout or "" if capture else ""


PRE_COMMIT_SHIM = "File generated by pre-commit"
"""The header classic pre-commit writes into the hook it installs.

Read rather than merely noticing that *a* hook is there, because the three things that hook
could be want three different answers and only its first lines tell them apart: prek writes
``File generated by prek`` into its own shim, and a hand-written hook carries neither
marker. Verified against pre-commit 4.4.0 and prek 0.5.2 rather than assumed.
"""


def _generated_by_pre_commit(path: Path) -> bool:
    """Say whether a path holds a hook classic pre-commit generated.

    Args:
        path: The hook, which need not exist.

    Returns:
        True when the file is readable and carries pre-commit's own header. A missing,
        unreadable or binary file is not one, which is why the read is guarded rather than
        preceded by an ``is_file`` check.
    """
    try:
        return PRE_COMMIT_SHIM in path.read_text(errors="replace")
    except OSError:
        return False


def _hook_path(root: Path, git: str) -> Path:
    """Locate the ``pre-commit`` hook, asking git where this repository keeps its hooks.

    ``root / ".git" / "hooks"`` is wrong wherever ``.git`` is a *file* rather than a
    directory: a linked worktree and a submodule both keep their hooks under the parent's
    git directory. A check that looked in the wrong place would report "no legacy hook" for
    exactly the checkouts most likely to be carrying one, and silently.

    Args:
        root: Repository root.
        git: The git executable.

    Returns:
        Where the hook would be, whether or not it exists. Falls back to the default
        location when git answers nothing, which is what happens outside a repository --
        where nothing exists to be found and the question does not matter.
    """
    named = _git(git, ["rev-parse", "--git-path", "hooks/pre-commit"], root, capture=True).strip()
    return Path(named) if Path(named).is_absolute() else root / (named or ".git/hooks/pre-commit")


def install_hooks(cfg: Config) -> None:
    """Install the prek git hooks unless an external manager owns ``core.hooksPath``.

    Neutral, and here rather than in a language module, because all three ``install``
    recipes carry it verbatim -- python.mk, rust.mk and go.mk each end with the same
    twelve lines of shell. prek provisions each hook's own toolchain, so there is nothing
    language-specific left in it.

    ``-c`` must be passed here *and* in :func:`fmt`: prek bakes the flag into the generated
    shim, so without it the commit-time gate rediscovers nested projects and stops meaning
    what ``fmt`` means.

    **``--force`` is passed when, and only when, the hook in place is pre-commit's own.**
    Bare ``prek install`` on a repository that already has a classic hook moves it to
    ``pre-commit.legacy`` and enters *migration mode*, where prek runs the legacy hook too
    -- and pre-commit's generated script refuses to run in that situation, so ``git commit``
    fails, telling the reader to report a bug against pre-commit. It does not heal: once the
    ``.legacy`` file exists every later ``install`` re-enters migration mode, and ``install``
    is a prerequisite of nearly every gate, so the broken commit path is reaffirmed by each
    gate the consumer runs. This lands on the 0.x upgrade, which is to say on everybody. See
    #171.

    So the condition is the *file*, not the flag. Forcing unconditionally would be simpler
    and would take a hand-written ``.git/hooks/pre-commit`` with it, on the next ``test``,
    for one line of output -- and ``core.hooksPath`` does not cover a hook someone wrote in
    the default location. Migration mode is the right answer for that hook: it keeps
    running, prek says it moved it, and the ``.legacy`` it leaves is not a generated shim, so
    a later run reaches this check and still keeps hands off. What is discarded here is only
    ever a script the tool that wrote it says to remove.

    Args:
        cfg: The resolved config.
    """
    if not (cfg.root / ".pre-commit-config.yaml").is_file():
        return
    git = shutil.which("git") or "git"
    hooks_path = _git(git, ["config", "--get", "core.hooksPath"], cfg.root, capture=True).strip()
    if hooks_path:
        print("[INFO] skipping hook install: core.hooksPath is set")
        return
    hook = _hook_path(cfg.root, git)
    # Both, because they are two stages of one state: the live hook before prek has moved
    # it, the `.legacy` sibling after. Either one being pre-commit's means the commit path
    # is broken or about to be.
    legacy = hook.parent / f"{hook.name}.legacy"
    stale = [path for path in (hook, legacy) if _generated_by_pre_commit(path)]
    if stale:
        print(f"[INFO] replacing pre-commit's own hook ({', '.join(path.name for path in stale)}) with prek's")
    # A hook-install failure warns rather than fails, as the make recipes do: it does not
    # invalidate the environment that was just built.
    force = ("-f",) if stale else ()
    uvx("prek", "install", *force, "-c", ".pre-commit-config.yaml", cwd=cfg.root, check=False)
