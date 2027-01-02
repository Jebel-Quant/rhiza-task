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
from pathlib import Path

from ..config import Config
from ..spec import Failed, Guard, Skip, task
from ..uv import TOOL_NOT_FOUND, not_started, tool, uv_run, uvx
from . import docstrings, fences

TODO_PATTERN = re.compile(r"\b(TODO|FIXME|HACK)(\([^()]*\))?:")
"""A marker with its colon, and the name or issue Go's style puts between: ``(alice)`` (#418)."""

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

CACHE_MARKER = "CACHEDIR.TAG"
"""The file that marks a folder as a cache, by the convention cargo, uv and pytest follow.

This is how cargo's ``target/`` is recognised. ``cargo package`` unpacks a copy of the crate in
there, so each TODO was listed twice (#376); skipping every ``target`` by name would have hidden
a source folder that happens to be called that. See https://bford.info/cachedir/.
"""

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

TEST_FILES = Guard("tests_folder", glob=("test_*.py", "*_test.py"), reason="no test files found")
"""The files pytest collects by default, in both of its spellings.

Only the first was asked for once, so a suite named ``*_test.py`` throughout was skipped and
its failing tests passed (#371). A repository that sets its own ``python_files`` is not read.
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
    pin = f"semgrep{cfg.semgrep_version}" if cfg.semgrep_version else None
    uvx("semgrep", "--error", "--config", str(rules), *cfg.source_folders, from_=pin, cwd=cfg.root)


LYCHEE_INSTALL_URL = "https://lychee.cli.rs/installation/"

HAVE_LYCHEE = Guard(tool="lychee", reason=f"lychee not found; see {LYCHEE_INSTALL_URL}")
"""lychee is a Rust binary with no PyPI distribution, so uv cannot provision it and the task
uses whichever one is on PATH. A machine without one skips with the install page, the shape
``lfs`` uses for git-lfs, rather than downloading a binary as a side effect of a task (#246)."""

LINK_DOCUMENTS = ("README.md", "CONTRIBUTING.md")
"""The top-level documents checked when present, alongside every markdown file under
``docs_folder``."""


def _link_runs(cfg: Config) -> list[list[str]]:
    """Return lychee's arguments for the top-level documents and for the docs, as far as there are any.

    Args:
        cfg: The resolved config.

    Returns:
        One list for each run.
    """
    documents = [name for name in LINK_DOCUMENTS if (cfg.root / name).is_file()]
    runs = [["--include-fragments", *documents]] if documents else []
    if cfg.path("docs_folder").is_dir():
        runs.append([f"{cfg.docs_folder}/**/*.md"])
    return runs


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

    Links to a heading are followed from the top-level documents only. lychee names a heading as
    GitHub does, which is where those are read. The site names some differently, so in the docs it
    reported sound links; there, ``book`` with ``book_strict`` finds the dead ones.

    The docs glob is passed to lychee unexpanded, since there is no shell here to expand it,
    and lychee expands globs itself.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When there is no README, CONTRIBUTING or docs folder to check.
    """
    runs = _link_runs(cfg)
    if not runs:
        raise Skip("no README.md, CONTRIBUTING.md or docs folder to check")
    for run in runs:
        tool("lychee", "--offline", "--no-progress", *run, cwd=cfg.root)


@task("rhiza-test", "run the rhiza repository checks", section="Quality", needs=("install",))
def rhiza_test(cfg: Config) -> None:
    """Run the ``pytest-rhiza`` checks, and the examples in the docstrings and the README.

    The check modules are enumerated rather than globbed: ``--pyargs pytest_rhiza.checks`` would
    collect the opt-in ones too. A Rust or Go project has none of its own, and then only its
    README is checked. See
    :data:`~rhiza_task.config.DEFAULT_RHIZA_CHECKS`.

    ``install`` is a prerequisite because :mod:`rhiza_task.tasks.docstrings` imports the project's own
    packages, which needs the dependencies present.

    ``RHIZA_DOCTEST_FOLDERS`` is what tells ``test_imports`` where to look. Without it the check
    reads ``src``, so a repo whose Python lives anywhere else got a skip and a **green** gate.
    The name is from when pytest-rhiza ran the doctests.

    No check is deselected while a release is in flight, and none needs to be. pytest-rhiza's
    version checks assert that the declared version is *not behind* the newest tag rather than
    *equal* to it (pytest-rhiza#62), so a release PR, whose bump leads every tag, already
    passes. A release that stalled after its bump is caught by pytest-rhiza itself
    (``test_the_bump_that_produced_this_version_was_tagged``, #85 and #117). This task used to
    deselect the equality check by name during a release. That name stopped existing before
    pytest-rhiza v0.4.0, so the deselection had excluded nothing for every default pin since,
    and it went in #256.

    The README's examples are checked here and not by pytest-rhiza, since
    :mod:`rhiza_task.tasks.fences` already does the same for the docs tree.

    The pin the checks are provisioned from is :func:`_provider`'s answer rather than the
    setting itself, so a repository can spell "resolve them from my own environment".

    Args:
        cfg: The resolved config.
    """
    # Without a name pytest would collect the project's own suite.
    if cfg.rhiza_checks:
        uv_run(
            "pytest",
            "--pyargs",
            *cfg.rhiza_checks,
            cwd=cfg.root,
            withs=_provider(cfg),
            # pytest-rhiza splits this on whitespace, so the extras ride along (#272).
            env={"RHIZA_DOCTEST_FOLDERS": " ".join(cfg.source_folders)},
        )
    else:
        print("[INFO] no pytest-rhiza check is for this project's layers")
    docstrings.check(cfg, _provider(cfg))
    fences.check_readme(cfg)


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
    for path in sorted(_walk(cfg.root, cfg.path("book_output"))):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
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
    so the reader who finds out is a newcomer, at the worst moment. The code in ``README.md`` is
    checked by :func:`rhiza_test`, and not here a second time.

    Which languages are checked, how, and why two of them can go unavailable on a working
    machine all live in :mod:`rhiza_task.tasks.fences`, which holds the checker. This is the
    registration and the argument for the gate; that module is the implementation.

    ``install`` is a prerequisite because the executed half imports the project's own
    packages, exactly as :func:`rhiza_test` does for the docstrings.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the tree holds no checkable fence, so nothing was measured. A docs tree
            documenting nothing runnable would otherwise score a silent pass, which is the
            failure this gate exists to make visible.
        Failed: When at least one example is broken or stale.
    """
    fences.check(cfg)


BRANCH_FIELDS = "%(refname:lstrip=2)%09%(upstream:track)%09%(worktreepath)"
"""What ``clean`` asks git about each local branch: its name, upstream state and worktree.

``lstrip=2`` rather than ``:short``, which answers ``heads/x`` when a tag is also named ``x``,
and ``git branch -D`` does not accept that spelling.
"""


@task("clean", "remove build artifacts and stale local branches", section="Dev")
def clean(cfg: Config) -> None:
    """Remove ignored files, build artifacts, and local branches whose remote is gone.

    ``.env`` files are preserved: they hold local configuration that is expensive to
    reconstruct and is not an artifact. So is anything git tracks, whatever it is called.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When there is no git, or it cannot answer: it is also what says an artifact may
            be deleted.
    """
    git = shutil.which("git")
    if git is None:
        raise Failed(TOOL_NOT_FOUND, "git not found")
    # Asked once before anything goes. Git refuses a checkout another user owns, as in many
    # containers, and its silence read as "not tracked": a committed `dist/` was deleted (#409).
    _is_tracked(git, cfg.root, *CLEAN_ARTIFACTS)
    _git(git, ["clean", "-d", "-X", "-f", "-e", "!.env", "-e", "!.env.*"], cfg.root)

    eggs = sorted(egg.name for egg in cfg.root.glob("*.egg-info"))
    # A dict rather than a set, to drop a `book_output` the tuple already names and keep the order.
    for name in dict.fromkeys((*CLEAN_ARTIFACTS, cfg.book_output, *eggs)):
        _remove_artifact(git, cfg.root, name)

    print("[INFO] removing local branches with no remote counterpart")
    _git(git, ["fetch", "--prune"], cfg.root)
    # Fields rather than `git branch -vv`, whose lines end in the commit subject: a subject
    # quoting `[origin/x: gone]` got a never-pushed branch force-deleted (#325). No field here
    # is free text, and a ref name cannot hold a tab.
    listing = _git(git, ["for-each-ref", f"--format={BRANCH_FIELDS}", "refs/heads"], cfg.root, capture=True)
    for line in listing.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            raise Failed(1, f"git listed a branch in an unknown form: {line!r}")
        branch, track, worktree = parts
        # A worktree path marks the current or a worktree-checked-out branch; neither can be
        # deleted, and attempting it is how the make recipe's xargs used to fail.
        if track == "[gone]" and not worktree:
            _git(git, ["branch", "-D", branch], cfg.root)


def _remove_artifact(git: str, root: Path, name: str) -> None:
    """Remove one build artifact, unless git tracks it or something inside it.

    The names are only a guess at what a build wrote. ``build/`` is also where many Go
    projects commit their packaging files, and removing it lost any uncommitted edit in there
    (#358). Asking git settles it: what is tracked is somebody's work and not an artifact.

    Args:
        git: The git executable.
        root: Repository root.
        name: The file or folder, relative to the root.
    """
    target = root / name
    if not target.exists():
        return
    if _is_tracked(git, root, name):
        print(f"[INFO] keeping {name}: git tracks it, or files in it")
    elif target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    else:
        target.unlink(missing_ok=True)


def _is_tracked(git: str, root: Path, *names: str) -> bool:
    """Say whether git tracks any of these paths, or anything inside them.

    Args:
        git: The git executable.
        root: Repository root.
        *names: Files or folders, relative to the root.

    Returns:
        True when git lists at least one file.

    Raises:
        Failed: When git cannot answer, which is not the same as no.
    """
    return bool(_git(git, ["ls-files", "--", *names], root, capture=True, check=True))


def _provider(cfg: Config) -> tuple[str, ...]:
    """Return the ``--with`` arguments that provide pytest-rhiza, or nothing at all.

    :attr:`~rhiza_task.config.Config.pytest_rhiza` is pinned by default, which is right for
    a consumer: a gate should run the assertions of a known release rather than whatever the
    checks repository's HEAD says today. **Empty means the opposite** -- omit ``--with``
    entirely and let ``uv run`` resolve pytest-rhiza from the project environment, which is
    how a repository tries an unreleased check against a real subject without publishing
    something first. It is a real choice rather than an absent one, so it is honoured rather
    than defaulted over.

    Spelling it needs TOML, for the reason :func:`~rhiza_task.settings._from_env_file` gives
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


def _walk(root: Path, book_output: Path) -> list[Path]:
    """Return the files worth scanning for TODO comments.

    Symlinks are not followed, as the make recipe's ``find`` did not. A linked file inside the
    tree is reached under its own name anyway, and a link to a parent folder was walked until
    the OS refused the path: two of them were enough for a run that did not end (#362).

    Args:
        root: Repository root.
        book_output: The built site, skipped wherever it is configured to be.

    Returns:
        Matching files, with skipped directories pruned.
    """
    found: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        folders, files = _contents(current)
        if current != root and any(file.name == CACHE_MARKER for file in files):
            continue
        stack += [folder for folder in folders if folder.name not in TODO_SKIP_DIRS and folder != book_output]
        found += [file for file in files if file.suffix in TODO_SUFFIXES]
    return found


def _contents(folder: Path) -> tuple[list[Path], list[Path]]:
    """List a folder's subfolders and files, leaving out symlinks.

    A folder that cannot be read has nothing to report, for the reason :func:`todos` gives
    about a file: one of them must not cost the report the rest of the tree (#387).

    Args:
        folder: The folder.

    Returns:
        The subfolders and the files, both empty when the folder cannot be read.
    """
    try:
        entries = [entry for entry in folder.iterdir() if not entry.is_symlink()]
        folders = {entry for entry in entries if entry.is_dir()}
    except OSError:
        return [], []
    return list(folders), [entry for entry in entries if entry not in folders]


def _git(git: str, args: list[str], cwd: Path, capture: bool = False, check: bool = False) -> str:
    """Run a git command, tolerating failure unless told otherwise.

    Args:
        git: The git executable.
        args: Arguments.
        cwd: Working directory.
        capture: Return stdout instead of streaming it.
        check: Raise when git fails. For a question whose empty answer means something.

    Returns:
        Captured stdout, or an empty string.

    Raises:
        Failed: When git cannot be started, or when ``check`` and it failed, with the first
            line of its own message.
    """
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            [git, *args],
            cwd=cwd,
            check=False,
            # git writes UTF-8 whatever the locale, as :func:`~rhiza_task.uv.capture` says of the rest.
            encoding="utf-8",
            errors="replace",
            capture_output=capture,
        )
    except OSError as exc:
        raise not_started(git, exc) from exc
    if check and result.returncode:
        reason = next(iter((result.stderr or "").splitlines()), "no message")
        raise Failed(result.returncode, f"git {args[0]} failed: {reason}")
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
        return PRE_COMMIT_SHIM in path.read_text(encoding="utf-8", errors="replace")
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
    git = shutil.which("git")
    if git is None:
        # Not a failure: a slim container image often has no git, and nothing commits there.
        print("[INFO] skipping hook install: git not found")
        return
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
