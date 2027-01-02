"""Find the documentation pages that ``nav:`` in ``mkdocs.yml`` leaves out, for ``book-nav``.

Registers no task, and has one public entry point, :func:`pages_outside`. Such a page is built and
published, and no reader finds it; zensical says nothing about it. The rules come from
pytest-rhiza's ``test_docs``, which this replaces.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from ..config import Config
from ..uv import capture

_LOCK = ".rhiza/template.lock"
"""Where a sync writes which files the rhiza template owns."""

_PATTERNS = re.compile(r"^(?:not_in_nav|exclude_docs):[^\n]*\n((?:[ \t]+[^\n]*(?:\n|$)|[ \t]*\n)*)", re.MULTILINE)
"""mkdocs's own two settings for pages that are meant to be in no menu, one pattern a line."""

_OWNED = re.compile(r"^files:[ \t]*\n((?:[ \t]*- [^\n]*(?:\n|$))*)", re.MULTILINE)
"""The list of files in the lock. The sync writes one plain path a line."""


def _left_out(config: str) -> list[str]:
    """Return the patterns of pages that ``mkdocs.yml`` says are in no menu.

    Args:
        config: The contents of ``mkdocs.yml``.

    Returns:
        The patterns, in order. Comments and blank lines are among them, and name no page.
    """
    return [line.strip() for block in _PATTERNS.findall(config) for line in block.splitlines()]


def _matches(page: PurePosixPath, pattern: str) -> bool:
    """Return whether a pattern, written as in ``.gitignore``, names a page or a folder above it.

    Args:
        page: The page, relative to the docs folder.
        pattern: The pattern, without a leading ``!``.

    Returns:
        True when it does.
    """
    name = pattern.strip("/").removeprefix("**/")
    anchored = "/" in pattern.rstrip("/").removeprefix("**/")
    folders = [*page.parents][:-1]
    paths = folders if pattern.endswith("/") else [page, *folders]
    return any(fnmatch(path.as_posix() if anchored else path.name, name) for path in paths)


def _is_left_out(page: PurePosixPath, patterns: list[str]) -> bool:
    """Return whether the last pattern naming a page leaves it out; ``!`` takes it back in.

    Args:
        page: The page, relative to the docs folder.
        patterns: What :func:`_left_out` returned.

    Returns:
        True when the page is meant to be in no menu.
    """
    matching = [pattern for pattern in patterns if _matches(page, pattern.removeprefix("!"))]
    return bool(matching) and not matching[-1].startswith("!")


def _not_the_projects(cfg: Config) -> set[Path]:
    """Return the files nobody here can add to the menu for good.

    Those git ignores were made by a build. Those the template owns come back with every sync,
    and it is the template that knows whether they belong in a menu.

    Args:
        cfg: The resolved config.

    Returns:
        Their paths. Outside a git checkout, only the template's.
    """
    ignored = capture(
        "git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", cfg.docs_folder, cwd=cfg.root
    )
    lock = cfg.root / _LOCK
    owned = _OWNED.search(lock.read_text(encoding="utf-8")) if lock.is_file() else None
    entries = owned[1].splitlines() if owned else []
    listed = [entry.strip().removeprefix("- ").strip(" \"'") for entry in entries]
    return {cfg.root / name for name in (*ignored.split("\0"), *listed) if name}


def _pages(cfg: Config) -> Iterator[PurePosixPath]:
    """Yield the project's own pages, without those mkdocs does not publish.

    It leaves out hidden files, the theme's ``templates`` and a ``README.md`` beside an ``index.md``.

    Args:
        cfg: The resolved config.

    Yields:
        Each page, relative to the docs folder.
    """
    docs = cfg.path("docs_folder")
    others = _not_the_projects(cfg)
    for path in sorted(docs.rglob("*.md")):
        page = PurePosixPath(path.relative_to(docs).as_posix())
        shadowed = page.name == "README.md" and path.with_name("index.md").is_file()
        hidden = page.parts[0] == "templates" or any(part.startswith(".") for part in page.parts)
        if not (shadowed or hidden or path in others):
            yield page


def pages_outside(cfg: Config, config: str, targets: Iterable[str]) -> list[str]:
    """Return the pages that are in the docs folder and not in the menu.

    Args:
        cfg: The resolved config.
        config: The contents of ``mkdocs.yml``.
        targets: What its ``nav:`` names. A folder counts for every page in it, which is how the
            plugins that write part of a menu are told about one.

    Returns:
        The pages, relative to the docs folder, in order.
    """
    named = {PurePosixPath(target) for target in targets}
    patterns = _left_out(config)
    return [
        page.as_posix()
        for page in _pages(cfg)
        if named.isdisjoint((page, *[*page.parents][:-1])) and not _is_left_out(page, patterns)
    ]
