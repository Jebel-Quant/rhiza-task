"""What the tasks around docker, gh, git-lfs, tectonic and marp have in common.

What is asserted for each is the argument vector it builds, and the outcome when the tool it
wraps is not installed. Every test patches ``shutil.which`` rather than the individual ``have``
bindings. :meth:`~rhiza_task.spec.Guard.check`, :func:`~rhiza_task.spec.have` and the task
bodies all reach the same function, so one patch covers the guard and the body and they cannot
disagree about whether a tool is present.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import REGISTRY, Guard, Skip
from rhiza_task.tasks import lfs as lfs_tasks

from .conftest import FRAGMENT_TARGETS


def test_every_retired_target_has_a_task() -> None:
    """No fragment target loses its name in the move to the CLI.

    The point of the migration is that ``make view-prs`` keeps working through the shim's
    catch-all, which it only does if the task is spelled identically.
    """
    for fragment, targets in FRAGMENT_TARGETS.items():
        for target in targets:
            assert target in REGISTRY, f"{fragment}'s {target} has no task"
            assert REGISTRY[target].layer is None, f"{target} should be language-neutral"


def _add_dockerfile(root: Path) -> None:
    """Write ``docker/Dockerfile``.

    Args:
        root: The repository root.
    """
    (root / "docker").mkdir()
    (root / "docker" / "Dockerfile").write_text("FROM scratch\n")


BUNDLE_EVIDENCE: dict[str, Callable[[Path], object]] = {
    "docker.mk": _add_dockerfile,
    "lfs.mk": lambda root: (root / ".gitattributes").write_text("*.parquet filter=lfs diff=lfs merge=lfs -text\n"),
    "paper.mk": lambda root: (root / "docs" / "paper").mkdir(parents=True),
    "presentation.mk": lambda root: (root / "PRESENTATION.md").write_text("# Slides\n"),
}
"""What a repository that has adopted each bundle contains, and so what ``list`` looks for.

``github.mk`` is absent on purpose: its helpers query the forge, and every repository
rhiza manages has one, so they apply everywhere.
"""


class TestApplies:
    """``list`` shows a bundle's tasks only where the repository uses the bundle."""

    @pytest.mark.parametrize("fragment", sorted(BUNDLE_EVIDENCE))
    def test_a_bundle_applies_only_once_its_evidence_exists(self, fragment: str, cfg: Config) -> None:
        """Every target of the fragment is out of ``list`` in a bare repo and back once it is used.

        Args:
            fragment: The make fragment whose targets are checked.
            cfg: A config resolved against a repository with none of the bundles' files.
        """
        specs = [REGISTRY[target] for target in FRAGMENT_TARGETS[fragment]]
        assert all(spec.applies is not None and not spec.applies(cfg) for spec in specs)
        BUNDLE_EVIDENCE[fragment](cfg.root)
        assert all(spec.applies is not None and spec.applies(cfg) for spec in specs)

    def test_github_helpers_apply_everywhere(self) -> None:
        """The forge helpers carry no predicate, so ``list`` always shows them."""
        assert all(REGISTRY[target].applies is None for target in FRAGMENT_TARGETS["github.mk"])

    def test_gitattributes_without_an_lfs_filter_is_not_lfs(self, cfg: Config) -> None:
        """A ``.gitattributes`` that only normalises line endings has not adopted LFS.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / ".gitattributes").write_text("* text=auto eol=lf\n")
        assert not lfs_tasks.uses_lfs(cfg)


class TestToolGuard:
    """``Guard(tool=...)``, which is what ``require-gh`` and ``require-marp`` were."""

    def test_missing_tool_skips_with_the_reason(self, present: set[str], tmp_path) -> None:
        """An absent tool is a skip carrying the install hint.

        Args:
            present: The installed-tool set, left empty.
            tmp_path: pytest's temporary directory.
        """
        with pytest.raises(Skip, match="install from"):
            Guard(tool="gh", reason="gh not found; install from https://example.invalid").check(tmp_path, {})

    def test_present_tool_passes(self, present: set[str], tmp_path) -> None:
        """A present tool satisfies the guard.

        Args:
            present: The installed-tool set.
            tmp_path: pytest's temporary directory.
        """
        present.add("gh")
        Guard(tool="gh").check(tmp_path, {})

    def test_strict_turns_a_missing_tool_into_a_failure(self, repo, present: set[str]) -> None:
        """``--strict`` is how a caller opts into the fragment's hard-fail behaviour.

        Args:
            repo: The throwaway repository.
            present: The installed-tool set, left empty.
        """
        state = runner.run(["view-prs"], Config.load(root=repo, strict=True))
        assert state.results[0].status is Status.FAILED
