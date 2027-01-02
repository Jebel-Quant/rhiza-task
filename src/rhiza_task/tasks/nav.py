"""Compare the ``nav:`` block of ``mkdocs.yml`` with the built book, for ``book-nav``.

Registers no task, like :mod:`~rhiza_task.tasks.fences`, and has the same shape: one public
entry point, :func:`check`, that takes the gate's whole body, so the helpers stay private.
Extracted when :mod:`~rhiza_task.tasks.book` reached the accumulation ceiling (#458).
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from ..config import Config
from ..spec import Failed, Skip
from .menu import pages_outside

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
    names no file. A link (:data:`_NAV_LINK`: any scheme, or an absolute path) is not this gate's to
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


# Split out from the loop above rather than inlined. One line's grammar and the block's extent
# are genuinely separate questions, there is no ordering between them to protect, and inlining
# both put the function at C (12) for no gain.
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


def check(cfg: Config) -> None:
    """Fail when a nav target is missing from the built site, and report the pages in no menu.

    A page outside the menu works, so it is a warning unless ``book_nav_strict`` is set. rhiza's book
    workflow runs this gate before publishing, and would otherwise hold back a sound site.

    Markdown targets are resolved through :func:`_built_candidates`; assets are matched
    verbatim. Why the gate exists, and why ``book`` does not depend on it, is on the task:
    :func:`rhiza_task.tasks.book.book_nav`.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the book has not been built, or ``mkdocs.yml`` declares no nav targets.
        Failed: When at least one nav target is missing from the built site, or, with
            ``book_nav_strict``, a page is missing from the menu.
    """
    output = cfg.path("book_output")
    if not output.is_dir():
        raise Skip(f"no built book at '{cfg.book_output}'; run `rhiza-task book` first")

    config = (cfg.root / "mkdocs.yml").read_text(encoding="utf-8", errors="replace")
    targets = _nav_targets(config)
    if not targets:
        raise Skip("mkdocs.yml declares no nav targets")

    outside = pages_outside(cfg, config, targets)
    for page in outside:
        print(f"[{'ERROR' if cfg.book_nav_strict else 'WARN'}] not in the menu, so no reader finds it: {page}")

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
    if outside and cfg.book_nav_strict:
        raise Failed(
            1,
            f"{len(outside)} page(s) missing from `nav` in mkdocs.yml -- add each, or list it under `not_in_nav` there",
        )
    print(f"[SUCCESS] all {len(targets)} nav target(s) resolve in {cfg.book_output}/")
