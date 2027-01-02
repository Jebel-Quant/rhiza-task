"""Whether the version in ``pyproject.toml`` and the release tags agree.

Registers no task, like :mod:`~rhiza_task.tasks.fences`: ``release-state`` and ``rhiza-test`` both
call :func:`check`. It was ``test_pyproject`` in pytest-rhiza. No standard tool asks these
questions, and a release goes wrong when the answer is no:

- The version is MAJOR.MINOR.PATCH, and not behind the newest tag.
- Once a version is on the default branch, its tag follows within ``release_grace_days``.
  ``/rhiza:release`` bumps by pull request and tags afterwards, so being ahead of the tags is
  normal for a while. A release that stopped in between looks the same, except that it stays so.
- bump-my-version finds its config, and only that one. Where it finds none it does not fail: it
  takes the current version from the last tag it can reach (jebel-quant/rhiza#1453).
- It neither commits nor tags in a project that releases with ``/rhiza:release``, which does both.
"""

from __future__ import annotations

import re
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from ..config import Config
from ..spec import Failed, Skip
from ..uv import capture

MANIFEST = "pyproject.toml"

BUMP_CONFIGS = (".bumpversion.toml", ".bumpversion.cfg", "setup.cfg", MANIFEST)
"""The files bump-my-version looks for its config in, in its order."""

SECONDS_PER_DAY = 86_400


def check(cfg: Config) -> None:
    """Check the version, its bump-my-version config and its release tags.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When a rule is broken. All of them are printed first.
        Skip: When none is, but git could not say whether the release was tagged.
    """
    manifest = _read(cfg.root / MANIFEST)
    if manifest is None:
        raise Failed(1, f"there is no readable {MANIFEST}")
    version = _written_version(manifest)
    problems = list(_config_problems(cfg, manifest, version))
    gap = None
    if version is None:
        print("[INFO] the version comes from git, so it cannot disagree with the tags")
    elif (declared := _release_version(version)) is None:
        problems.append(f"the version {version!r} is not MAJOR.MINOR.PATCH")
    else:
        try:
            problems += _tag_problems(cfg, version, declared)
        except Skip as unanswered:
            gap = unanswered
    for problem in problems:
        print(f"[ERROR] {problem}")
    if problems:
        raise Failed(1, f"{len(problems)} problem(s) with the version or its release config")
    if gap:
        raise gap


def _read(path: Path) -> dict[str, Any] | None:
    """Parse a TOML file.

    Args:
        path: The file.

    Returns:
        Its content, or None when it is missing or malformed.
    """
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _table(value: object, *keys: str) -> dict[str, Any] | None:
    """Return a nested table.

    Args:
        value: A parsed file.
        *keys: The path to the table.

    Returns:
        The table, or None when it is not there or is something else.

    Examples:
        >>> _table({"tool": {"bumpversion": {"tag": False}}}, "tool", "bumpversion")
        {'tag': False}
        >>> _table({"tool": 1}, "tool", "bumpversion") is None
        True
    """
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else None


def _written_version(manifest: dict[str, Any]) -> str | None:
    """Return the version as written.

    Args:
        manifest: The parsed ``pyproject.toml``.

    Returns:
        The version, or None when the build backend supplies it.

    Raises:
        Failed: When there is neither, which must not read as a pass.
    """
    project = _table(manifest, "project") or {}
    version = project.get("version")
    if isinstance(version, str):
        return version
    if "version" in (project.get("dynamic") or ()):
        return None
    raise Failed(1, f"{MANIFEST} has no [project] version: write one, or list it in `dynamic`")


def _config_problems(cfg: Config, manifest: dict[str, Any], version: str | None) -> Iterator[str]:
    """Check what bump-my-version will do.

    Args:
        cfg: The resolved config.
        manifest: The parsed ``pyproject.toml``.
        version: The written version, or None for one from git, which nothing bumps.

    Yields:
        One sentence for each problem.
    """
    table = _table(manifest, "tool", "bumpversion")
    if version is not None:
        found = [name for name in BUMP_CONFIGS if _has_bump_config(cfg.root / name)]
        others = [name for name in found if name != MANIFEST]
        if not found:
            yield (
                f"bump-my-version has no config in {', '.join(BUMP_CONFIGS)}, so it would take the "
                f"version from the last tag. Add a [tool.bumpversion] table to {MANIFEST}"
            )
        if others:
            yield f"bump-my-version reads {', '.join(others)} before {MANIFEST}, and would not bump its version"
        current = (table or {}).get("current_version", version)
        if current != version:
            yield f"[tool.bumpversion] says current_version = {current!r}, but the version is {version!r}. Delete it"
    if table and (cfg.release_flow or (cfg.root / ".rhiza" / "template.yml").is_file()):
        # Only there: bump-my-version's own default is to commit and tag (pytest-rhiza#144).
        for key in ("commit", "tag"):
            if table.get(key):
                yield f"[tool.bumpversion] {key} must be false, because /rhiza:release does that itself"


def _has_bump_config(path: Path) -> bool:
    """Say whether bump-my-version would find its config in a file.

    Args:
        path: One of :data:`BUMP_CONFIGS`, which need not exist.

    Returns:
        True when it has the table, or the section in an INI file.
    """
    if path.suffix == ".cfg":
        return path.is_file() and "[bumpversion]" in path.read_text(encoding="utf-8", errors="replace")
    return _table(_read(path), "tool", "bumpversion") is not None


def _parse(text: str) -> Version | None:
    """Parse a version.

    Args:
        text: The version, without a leading ``v``.

    Returns:
        The version, or None when Python does not know its form.
    """
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _release_version(text: str) -> Version | None:
    """Parse a version that a release can have.

    Args:
        text: The version as written.

    Returns:
        The version, or None unless it is MAJOR.MINOR.PATCH, perhaps with a suffix Python knows.

    Examples:
        >>> [str(_release_version(text)) for text in ("1.2.3", "1.2.3rc1", "1.2.3.dev1")]
        ['1.2.3', '1.2.3rc1', '1.2.3.dev1']
        >>> [_release_version(text) for text in ("1.2", "1.2.3.4", "v1.2.3", "1.2.3garbage")]
        [None, None, None, None]
    """
    version = _parse(text) if text[:1].isdigit() else None
    return version if version and len(version.release) == 3 else None


def _newest_tag(tags: list[str]) -> tuple[Version, str] | None:
    """Find the tag of the newest release.

    Compared as versions, because git sorts ``v1.0.0-rc1`` after ``v1.0.0``. Tags without the
    ``v`` count only where none has it, and a single number, such as a year, never does.

    Args:
        tags: Every tag.

    Returns:
        The version and its tag, or None when no tag is a version.

    Examples:
        >>> _newest_tag(["v1.9.0", "v1.10.0", "v1.10.0-rc1", "vendored", "2.0.0"])[1]
        'v1.10.0'
        >>> _newest_tag(["1.9.0", "1.10.0", "2024"])[1]
        '1.10.0'
        >>> _newest_tag(["vendored", "2024"]) is None
        True
    """
    for form in (r"v\d", r"\d+\.\d"):
        found = [(version, tag) for tag in tags if re.match(form, tag) and (version := _parse(tag.removeprefix("v")))]
        if found:
            return max(found)
    return None


def _tag_problems(cfg: Config, version: str, declared: Version) -> Iterator[str]:
    """Compare the version with the release tags.

    Args:
        cfg: The resolved config.
        version: The version as written.
        declared: The same, parsed.

    Yields:
        One sentence when they disagree.

    Raises:
        Skip: When git cannot answer.
    """
    try:
        tags = capture("git", "tag", "--no-column", "--list", cwd=cfg.root, check=True)
    except Failed as error:
        raise Skip(f"cannot read the tags: {error}") from error
    newest = _newest_tag(tags.splitlines())
    if newest is None:
        raise Skip("no release tag to compare the version with. In CI, check out with `fetch-depth: 0`")
    released, tag = newest
    if declared < released:
        yield f"the version {version} is behind the newest tag {tag}, so the next release would reuse an old number"
    if declared <= released:
        return
    branch = _default_branch(cfg.root)
    merged = _merged_at(cfg.root, branch, version)
    if merged is None:
        return  # Not on the default branch yet: the release's pull request is open.
    days = int((time.time() - merged) // SECONDS_PER_DAY)
    if days > cfg.release_grace_days:
        yield (
            f"the version {version} has been on {branch} for {days} days without a tag, and the newest is {tag}: "
            f"its release was never finished. Tag it, or raise release_grace_days"
        )


def _default_branch(root: Path) -> str:
    """Name the default branch of the remote.

    Args:
        root: The repository root.

    Returns:
        Its remote-tracking name, such as ``origin/main``.

    Raises:
        Skip: When git does not know.
    """
    head = capture("git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=root)
    if head:
        return head
    # A clone has that one, `actions/checkout` does not (pytest-rhiza#117).
    for name in ("origin/main", "origin/master"):
        if capture("git", "rev-parse", "--verify", "--quiet", f"refs/remotes/{name}", cwd=root):
            return name
    raise Skip("git does not know the default branch, so whether the release was finished is unknown")


def _merged_at(root: Path, branch: str, version: str) -> int | None:
    """Find out when a version reached the default branch.

    That is the newest commit that has it while the one before it has not. Only the branch's own
    commits count, so a merged pull request is dated by its merge and not by its first commit.

    Args:
        root: The repository root.
        branch: The default branch.
        version: The version as written.

    Returns:
        The commit's time in seconds, or None when the branch has another version.

    Raises:
        Skip: When the history does not go back that far.
    """

    def has_version(commit: str) -> bool:
        """Say whether a commit has the version.

        Args:
            commit: The commit.

        Returns:
            True when its ``pyproject.toml`` has it as its own.
        """
        # `./`, because git reads a path from the top of the repository, which may be above the root.
        text = capture("git", "show", f"{commit}:./{MANIFEST}", cwd=root)
        try:
            project = _table(tomllib.loads(text), "project")
        except tomllib.TOMLDecodeError:
            return False
        return (project or {}).get("version") == version

    if not has_version(branch):
        return None
    # A signature shown by the user's `log.showSignature` would be in the output (pytest-rhiza#223).
    log = ("log", "--no-show-signature", "--first-parent", "--format=%H %ct")
    for line in capture("git", *log, branch, "--", MANIFEST, cwd=root).splitlines():
        commit, _, seconds = line.partition(" ")
        if has_version(f"{commit}^"):
            continue
        # The oldest commit of a shallow clone only seems to be the one that wrote everything.
        shallow = capture("git", "rev-parse", "--is-shallow-repository", cwd=root) == "true"
        if shallow and not capture("git", "rev-parse", "--verify", "--quiet", f"{commit}^", cwd=root):
            break
        return int(seconds)
    raise Skip("the history is too short to say when the version changed. In CI, check out with `fetch-depth: 0`")
