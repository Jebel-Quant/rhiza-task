"""The book and notebook tasks: book.mk and marimo.mk, as tasks.

``book`` is the third recipe that resists the declarative form: it aggregates the report-
producing gates, copies their output into the docs tree, exports every notebook, builds
the site, and generates a coverage badge.

The one artefact it does *not* copy is the paper's PDF. tectonic writes it beside its
source, and ``paper_folder`` is already inside ``docs_dir``, so the site build finds it
where it lies -- a prerequisite plus a ``nav`` entry, and no plumbing.

Its prerequisite list is also where make's no-op stubs came from. book.mk has to declare
``test:: ; @:``, ``benchmark:: ; @:``, ``stress:: ; @:`` and ``hypothesis-test:: ; @:``
so that ``book`` can depend on gates the ``tests`` bundle may not have contributed. The
runner skips unregistered prerequisites, so all four stubs are gone.
"""

from __future__ import annotations

import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from ..config import Config
from ..spec import Failed, Guard, Skip, task
from ..uv import uv_run, uvx
from .paper import AUX_SUFFIXES


# `paper` is a prerequisite for the same reason the other four are: it produces something
# the book publishes, and the book should be one command. It needs no copy step, unlike the
# `_tests/` tree -- tectonic writes the PDF beside its source, and `paper_folder` defaults to
# `docs/paper`, which is already inside `docs_dir`. So the build picks it up as an asset and
# mkdocs.yml only has to name it in `nav`.
#
# Safe to add because a *skipped* prerequisite does not block a dependent -- only FAILED and
# BLOCKED do (see `_run_one`) -- so a repository with no paper, or no tectonic, still builds
# its book. Under `--strict` a skip becomes a failure and would block `book`, which is worth
# knowing but is not new: `benchmark` and `stress` guard on folders most repositories do not
# have, so `--strict book` already required a repo that has all of them.
@task(
    "book",
    "build the companion book",
    section="Book",
    needs=("test", "benchmark", "stress", "hypothesis-test", "paper"),
)
def book(cfg: Config) -> None:
    """Build the MkDocs/Zensical site, with test reports and notebooks folded in.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When there is no ``mkdocs.yml`` to build.
        Failed: When the build fails, or puts the site in another folder than ``book_output``.
    """
    if not (cfg.root / "mkdocs.yml").is_file():
        raise Skip("no mkdocs.yml")

    _copy_reports(cfg)
    _export_notebooks(cfg)

    output = cfg.root / cfg.book_output
    shutil.rmtree(output, ignore_errors=True)
    uvx(
        f"zensical{cfg.zensical_version}",
        "build",
        "-f",
        str(cfg.root / "mkdocs.yml"),
        cwd=cfg.root,
        withs=cfg.mkdocs_extra_packages,
    )
    # Checked rather than created: zensical writes to `site_dir` from mkdocs.yml and has no flag
    # for it, so when that is another folder this one stays empty, and creating it here reported
    # an empty book as built (#360). The folder was deleted above, so anything in it is new.
    if not output.is_dir() or not any(output.iterdir()):
        raise Failed(
            1,
            f"the build wrote nothing to '{cfg.book_output}' -- set `site_dir: {cfg.book_output}` in mkdocs.yml, "
            f"or book_output to the site_dir it uses",
        )
    (output / ".nojekyll").touch()
    _prune_latex_artifacts(cfg, output)

    coverage = cfg.root / "_tests" / "coverage.xml"
    if coverage.is_file():
        # The book is worth having without its badge, so a failure warns and does not fail (#436).
        code = uvx(
            "genbadge[coverage]",
            "coverage",
            "-i",
            str(coverage),
            "-o",
            str(output / "coverage-badge.svg"),
            cwd=cfg.root,
            check=False,
        )
        if code:
            print(f"[WARN] genbadge exited {code}; the book has no coverage badge")
    print(f"[SUCCESS] book built at {cfg.book_output}/")


@task("serve", "build the book and serve it on port 8000", section="Book", needs=("book",))
def serve(cfg: Config) -> None:
    """Serve the built book over HTTP.

    Python's own server rather than an editor's built-in one, because the JetBrains server
    refuses to serve gitignored directories and ``_book`` is one.

    Bound to localhost, as the message says. The server's own default is every interface, so
    anyone on the same network could read an unpublished book (#436).

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When there is no built book. ``book`` skips without a ``mkdocs.yml``, and a
            skipped prerequisite does not block this task, which then crashed (#375).
    """
    if not cfg.path("book_output").is_dir():
        raise Skip(f"no built book at '{cfg.book_output}'")
    print("[INFO] serving at http://localhost:8000 (Ctrl-C to stop)")
    uv_run("python", "-m", "http.server", "8000", "--bind", "127.0.0.1", cwd=cfg.path("book_output"))


@task(
    "marimo",
    "start the Marimo editor",
    section="Book",
    needs=("install",),
    guards=(Guard("marimo_folder"),),
)
def marimo(cfg: Config) -> None:
    """Start a headless Marimo server on the notebook folder.

    ``--no-project`` is marimo.mk's: the editor runs against its own provisioned marimo
    rather than the project environment.

    Args:
        cfg: The resolved config.
    """
    uv_run(
        "marimo",
        "edit",
        "--no-token",
        "--headless",
        cwd=cfg.path("marimo_folder"),
        withs=("marimo",),
        no_project=True,
    )


@task(
    "marimo-validate",
    "check that every Marimo notebook runs",
    section="Book",
    needs=("install",),
    guards=(Guard("marimo_folder"),),
)
def marimo_validate(cfg: Config) -> None:
    """Run each notebook as a script, reporting per-notebook pass or fail.

    ``--script`` runs a notebook in the environment its PEP 723 header declares, as the
    ``book`` export (``--sandbox``) and rhiza's marimo workflow do. Running it in the project
    environment failed a notebook whose imports only its header names, and passed one whose
    header was missing an import the project happened to have (#310). uv falls back to the
    project environment for a notebook with no header.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the folder holds no notebooks.
        Failed: When any notebook fails to run.
    """
    notebooks = sorted(cfg.path("marimo_folder").glob("*.py"))
    if not notebooks:
        raise Skip(f"no notebooks in '{cfg.marimo_folder}'")

    failures: list[str] = []
    for notebook in notebooks:
        artefacts = cfg.root / "results" / notebook.stem
        artefacts.mkdir(parents=True, exist_ok=True)
        print(f"[INFO] validating {notebook.name} (artefacts -> {artefacts})")
        code = uv_run(
            str(notebook),
            cwd=cfg.root,
            uv_args=("--script",),
            check=False,
            env={"NOTEBOOK_OUTPUT_FOLDER": str(artefacts)},
        )
        if code:
            failures.append(notebook.name)

    if failures:
        raise Failed(1, f"{len(failures)} notebook(s) failed: {', '.join(failures)}")
    print(f"[SUCCESS] all {len(notebooks)} notebook(s) valid")


def _prune_latex_artifacts(cfg: Config, output: Path) -> None:
    """Remove the paper's auxiliary files from the built site, keeping the PDF and the source.

    The paper's source sits inside ``docs_dir`` so that its PDF needs no copy step, and the
    price is that everything *else* the build leaves beside it is copied into the site too.
    ``paper.log`` is the one that matters, and the one ``rhiza-task paper`` deliberately asks
    tectonic to keep: some 20 KB of build trace which records absolute paths from whichever
    machine ran the build.

    mkdocs would answer this with ``exclude_docs``. zensical does not implement it -- the
    note in ``docs/mkdocs-base.yml`` records that an excluded page is still written -- and
    deleting them at the source would throw away the log the run was asked to keep. So they
    are pruned here, from the output, where nothing reads them again.

    The suffix list is :data:`~rhiza_task.tasks.paper.AUX_SUFFIXES`, shared with
    ``paper-clean`` rather than restated: one list, two callers, and the difference between
    them is only whether the PDF goes with it -- which is the difference between publishing a
    build and discarding one.

    Scoped to the paper folder rather than swept over the whole site: ``.log`` and ``.out``
    are not LaTeX-specific names, and a consumer with a genuine ``debug.log`` under ``docs/``
    should keep it. The docs folder is ``docs_folder``, as in :func:`_copy_reports`: ``docs_dir``
    is mkdocs's setting, which this package does not read, so the two have to agree.

    Args:
        cfg: The resolved config.
        output: The built site directory.
    """
    paper = cfg.path("paper_folder")
    docs = cfg.path("docs_folder")
    if not paper.is_relative_to(docs):
        # The paper lives outside docs_dir, so the build never copied it and there is
        # nothing in the site to prune.
        return

    published = output / paper.relative_to(docs)
    if not published.is_dir():
        return
    for path in sorted(published.iterdir()):
        if path.is_file() and path.name.endswith(AUX_SUFFIXES):
            path.unlink(missing_ok=True)


COPIED_REPORTS = ".copied-by-rhiza-task"
"""The file in the published reports folder that lists what the last ``book`` put there."""

EXPORTED_NOTEBOOKS = ".exported-by-rhiza-task.html"
"""The same list for the notebook exports, in the folder they are written to (#416).

It ends in ``.html`` so that git ignores it. That folder usually holds the notebooks' sources
as well, so it is tracked, and the template ignores only ``docs/notebooks/*.html`` in it.
"""


def _copy_reports(cfg: Config) -> None:
    """Copy the test-report tree into the docs folder, if the gates produced one.

    What the previous run copied goes first. The copy only ever added files, so the coverage
    page of a deleted module was published for as long as the folder lived (#372).

    Args:
        cfg: The resolved config.
    """
    reports = cfg.root / "_tests"
    destination = cfg.path("docs_folder") / "reports"
    _remove_listed(destination / COPIED_REPORTS)
    if not reports.is_dir() or not any(reports.iterdir()):
        print("[WARN] no _tests output to fold into the book")
        return
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(reports, destination, dirs_exist_ok=True)
    copied = sorted(path.relative_to(reports).as_posix() for path in reports.rglob("*") if path.is_file())
    (destination / COPIED_REPORTS).write_text("\n".join(copied) + "\n", encoding="utf-8")
    _scrub_local_paths(cfg.root, destination)


def _remove_listed(manifest: Path) -> None:
    """Remove the files an earlier ``book`` wrote to a folder, and nothing else.

    From the list that run left rather than by clearing the folder: ``docs/reports`` is a
    plausible place for pages somebody wrote, and those must survive a build.

    Args:
        manifest: The list, inside the folder it describes. It need not exist.
    """
    if not manifest.is_file():
        return
    folder = manifest.parent.resolve()
    for name in manifest.read_text(encoding="utf-8").splitlines():
        # Resolved first: the list is an ordinary file, and an entry such as `../index.md`
        # must not reach outside the folder.
        target = (folder / name).resolve()
        if target.is_relative_to(folder) and target.is_file():
            target.unlink()
    manifest.unlink()


SCRUBBED_SUFFIXES = (".html", ".htm", ".xml", ".json", ".js", ".css", ".txt", ".svg")
"""Which report files are rewritten. Text formats only, so no binary is touched."""


def _scrub_local_paths(root: Path, destination: Path) -> None:
    """Mask absolute build paths in the *published* copy of the reports.

    A report is written for the machine that produced it and then published to the web,
    which is a change of audience nothing in the toolchain notices. Two paths leak:

    * the repository root, which pytest records as its ``rootdir``;
    * the home directory, because pytest-xdist stamps every test with the worker banner
      ``[gw0] darwin -- Python 3.11.15 <interpreter>``, and under ``uv run --with`` that
      interpreter lives in the user's uv cache. In this repository that was 300-odd
      occurrences in one ``report.html``.

    Neither is fixable upstream from here. coverage's own ``relative_files`` handles the
    coverage artefacts and is set in ``pyproject.toml``; the xdist banner has no setting,
    and dropping ``-n auto`` to avoid it would slow every consumer's suite to protect a
    report. So the copy is rewritten and ``_tests/`` is left exactly as produced, which is
    what a developer reads locally and where absolute paths are the useful form.

    Ordering matters: the root is replaced before the home directory, because on CI the
    root lives *inside* it and masking the shorter prefix first would leave a half-path.

    Known limit: matching is textual, so a Windows path embedded in JSON arrives
    backslash-escaped and is not recognised. The gate that publishes a book runs on Linux,
    so this is a real gap rather than a closed one.

    Args:
        root: The repository root, as the reports spell it.
        destination: The published copy, under the docs folder.
    """
    # `Path.home()` rather than $HOME: on Windows the variable is often unset, and the
    # masking has to be harmless there rather than crash.
    #
    # A folder that is itself the filesystem root is left out: masking `/` rewrites every URL and
    # closing tag in the report, and a container run under an arbitrary user id has HOME=/ (#405).
    masks = [(str(path), mask) for path, mask in ((root, "."), (Path.home(), "~")) if path != path.parent]
    for path in sorted(destination.rglob("*")):
        if not path.is_file() or not path.name.endswith(SCRUBBED_SUFFIXES):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # A report file that cannot be read as text is one this function has no opinion
            # about; skipping it must not cost the book its build.
            continue
        scrubbed = text
        for absolute, mask in masks:
            scrubbed = scrubbed.replace(absolute, mask)
        if scrubbed != text:
            path.write_text(scrubbed, encoding="utf-8")


MAX_NOTEBOOK_EXPORTS = 4
"""How many notebooks are exported at once, at most.

Each export is a process of its own that runs the whole notebook, with that notebook's
memory and whatever threads its libraries start. Four matches a standard GitHub runner's
cores; a workstation with more gains little, because the slowest notebook sets the time.
"""


def _export_notebooks(cfg: Config) -> None:
    """Export each notebook to a self-contained HTML file in the docs folder's ``notebooks``.

    Several run at once, because a book with many notebooks spent most of its build
    exporting them one by one. They are independent: ``--sandbox`` gives each its own
    environment, and each writes its own file. A failing export still fails the task, and
    the exports that have not started by then are dropped.

    What the previous run exported goes first, for the reason :func:`_copy_reports` gives: the
    page of a deleted notebook was published by every later build (#416).

    Args:
        cfg: The resolved config.
    """
    destination = cfg.path("docs_folder") / "notebooks"
    _remove_listed(destination / EXPORTED_NOTEBOOKS)
    folder = cfg.path("marimo_folder")
    if not folder.is_dir():
        print("[WARN] no marimo folder; skipping notebook export")
        return
    destination.mkdir(parents=True, exist_ok=True)
    notebooks = sorted(folder.glob("*.py"))
    # Before the exports rather than after, so that a run which fails halfway is cleaned up too.
    names = "".join(f"{notebook.stem}.html\n" for notebook in notebooks)
    (destination / EXPORTED_NOTEBOOKS).write_text(names, encoding="utf-8")

    def export(notebook: Path) -> None:
        """Export one notebook.

        Args:
            notebook: The notebook's source file.
        """
        target = destination / f"{notebook.stem}.html"
        print(f"[INFO] exporting {notebook.name} -> {target}")
        uv_run(
            "marimo",
            "export",
            "html",
            "--sandbox",
            notebook.name,
            "-o",
            str(target),
            cwd=folder,
            withs=("marimo",),
            grouped=True,
        )

    workers = min(MAX_NOTEBOOK_EXPORTS, os.cpu_count() or 1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # `list` because `map` is lazy about results: without it a `Failed` would be lost.
        list(pool.map(export, notebooks))


_NAV_KEY = re.compile(r"^nav:\s*(?:#.*)?$")
"""The ``nav:`` mapping's own line: top-level, so no leading whitespace."""

_NAV_LINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:|/")
"""A target that is a link and not a page: anything with a scheme, or an absolute path.

``mailto:`` and ``/api/`` were looked up in the built book and reported missing (#406).
"""

_NAV_SCALAR = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#](?:[^:#]|:(?=\S)|(?<=\S)#)*)"""
"""A YAML scalar: double-quoted, single-quoted or plain.

A plain one ends where YAML ends it, at a colon followed by a space or a ``#`` preceded by
one, so ``C#: x.md`` keeps its title whole and ``x.md # note`` loses its comment (#335).
"""

_NAV_ITEM = re.compile(rf"^-\s+(?P<first>{_NAV_SCALAR})(?P<colon>\s*:(?:\s+(?P<value>{_NAV_SCALAR}))?)?\s*(?:#.*)?$")
"""One list item: ``- path``, ``- Title: path``, or the section header ``- Title:``."""


def _nav_targets(text: str) -> list[str]:
    """Extract the file targets from a mkdocs ``nav:`` block.

    Hand-parsed rather than loaded with a YAML library, for the reason
    :func:`~rhiza_task.tasks.quality.docs_examples` hand-parses fences instead of pulling a
    markdown parser: this package declares three runtime dependencies and adding a fourth to
    read eleven lines of one file is the wrong trade. The subset relied on is the one mkdocs
    documents -- ``- Title: path`` and ``- path``, quoted or not, commented or not, nested
    under section keys -- and the
    parser is deliberately shallow: it collects targets and does not reconstruct the tree,
    because the tree is not what a missing file is about.

    Two things are skipped rather than reported. A section header (``- Guides:``, no value)
    names no file. An external target (anything carrying ``://``) is not this gate's to
    check -- reaching the network would make a docs build fail on someone else's outage,
    which is what ``weekly.yml``'s link checker is for.

    Args:
        text: The contents of ``mkdocs.yml``.

    Returns:
        Every in-repository nav target, in document order, with duplicates kept.
    """
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if _NAV_KEY.match(line)), None)
    if start is None:
        return []

    targets: list[str] = []
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # A non-indented line is the next top-level key, which ends the nav block -- unless it
        # is a list item, since YAML lets a list sit at its key's own indentation (#335).
        if not line[:1].isspace() and not line.startswith("- "):
            break
        target = _nav_target(stripped)
        if target:
            targets.append(target)
    return targets


# Split out from the loop above rather than inlined, which is the opposite of the choice the
# four C-ranked blocks elsewhere in this package defend -- and for the opposite reason. Those
# keep a flat shape because decomposing them would cost the reader something real: the order
# the guards fire in, or the one-branch-per-setting correspondence. Here there is no ordering
# to protect. One line's grammar and the block's extent are genuinely separate questions, and
# inlining both put the function at C (12) for no gain.
def _nav_target(item: str) -> str | None:
    """Return the file target a single nav list item names, if it names one.

    Args:
        item: One stripped line from inside the ``nav:`` block.

    Returns:
        The target, or None for a line that names no file -- a nested key with no ``- ``, a
        section header carrying no value, or a link.
    """
    match = _NAV_ITEM.match(item)
    if match is None:
        return None
    target = (match["value"] if match["colon"] else match["first"]) or ""
    if _NAV_LINK.match(target.strip("\"'")):
        return None
    return target.strip().strip("\"'") or None


def _built_candidates(target: str) -> tuple[str, ...]:
    """Return the paths a nav target may legitimately have become in the built site.

    A ``README.md`` is its folder's index page, so ``guide/README.md`` is written as
    ``guide/index.html`` and nowhere under its own name (#385).

    A markdown page is not published under its own name: with mkdocs's default
    ``use_directory_urls``, ``faq.md`` is written as ``faq/index.html``, and with it off as
    ``faq.html``. Both are correct, and which one applies is a theme-and-config question this
    function deliberately does not try to resolve -- accepting either is enough to answer
    "was this page built at all?", which is the question. Anything that is not markdown is an
    asset and is copied verbatim, so it has exactly one candidate.

    Args:
        target: A nav target as spelled in ``mkdocs.yml``.

    Returns:
        The candidate paths, relative to the built site, any one of which satisfies the nav
        entry.
    """
    if not target.endswith(".md"):
        return (target,)
    page = PurePosixPath(target)
    if page.name == "README.md":
        return (page.with_name("index.html").as_posix(),)
    stem = target[: -len(".md")]
    return (f"{stem}.html", f"{stem}/index.html")


@task(
    "book-nav",
    "check that every mkdocs nav entry resolves in the built book",
    section="Book",
    guards=(Guard(file="mkdocs.yml"),),
)
def book_nav(cfg: Config) -> None:
    """Fail when ``mkdocs.yml`` names a nav target the built site does not contain.

    The gap this closes, and it is a published one rather than a hypothetical: zensical
    reports ``No issues found`` for a nav entry whose page does not exist *and* for one whose
    asset does not exist. So `- Paper: paper/paper.pdf` survived a build in which
    ``rhiza-task paper`` had skipped for want of an engine, and the site deployed with a 404 in
    its own navigation, green the whole way. Every other gate here asks about the source; this
    is the only one that asks whether what was *published* holds together.

    **Not a prerequisite of** :func:`book`, deliberately. Half the nav entries in a repository
    like this one resolve only after the gates that produce them have run -- the two
    ``reports/`` pages need a ``_tests/`` tree, the paper needs tectonic -- and a
    repository without it must keep building its book, which is exactly what a *skipped*
    prerequisite buys. Making that a failure would break every consumer that documents a
    paper it cannot compile locally. So this is a separate gate, named by ``rhiza_book.yml``
    on the ref it deploys, where the entries are supposed to be complete and a dangling one is
    a defect rather than a machine's shape.

    Markdown targets are resolved through :func:`_built_candidates`; assets are matched
    verbatim.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the book has not been built, or ``mkdocs.yml`` declares no nav targets.
            Both are "the question is not askable", not "the answer is wrong".
        Failed: When at least one nav target is missing from the built site.
    """
    output = cfg.path("book_output")
    if not output.is_dir():
        raise Skip(f"no built book at '{cfg.book_output}'; run `rhiza-task book` first")

    targets = _nav_targets((cfg.root / "mkdocs.yml").read_text(encoding="utf-8", errors="replace"))
    if not targets:
        raise Skip("mkdocs.yml declares no nav targets")

    missing = [
        target
        for target in targets
        if not any((output / candidate).exists() for candidate in _built_candidates(target))
    ]
    for target in missing:
        print(f"[ERROR] nav target not in the built book: {target}")

    if missing:
        raise Failed(
            1,
            f"{len(missing)} of {len(targets)} nav target(s) missing from '{cfg.book_output}' -- "
            f"the site would publish a 404 in its own navigation",
        )
    print(f"[SUCCESS] all {len(targets)} nav target(s) resolve in {cfg.book_output}/")
