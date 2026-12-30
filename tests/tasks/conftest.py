"""Fixtures shared by the tests of the task modules."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

FRAGMENT_TARGETS = {
    "github.mk": ("view-prs", "view-issues", "failed-workflows", "workflow-status", "latest-release", "whoami"),
    "docker.mk": ("docker-build", "docker-run", "docker-clean"),
    "lfs.mk": ("lfs-install", "lfs-pull", "lfs-track", "lfs-status"),
    "paper.mk": ("paper", "paper-clean"),
    "presentation.mk": ("presentation", "presentation-pdf", "presentation-serve"),
}
"""Every target the five surviving fragments defined, minus the internal guards.

``require-gh``, ``gh-install`` and ``require-marp`` are absent on purpose: two were the
same "is it installed?" question spelled twice, and the third installed a global npm
package as a side effect. See the modules' docstrings.
"""


@pytest.fixture
def present(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Control which executables the tasks believe are installed.

    Args:
        monkeypatch: pytest's patcher.

    Returns:
        A mutable set of tool names; add to it to make a tool present.
    """
    installed: set[str] = set()

    def fake_which(name: str, *args: object, **kwargs: object) -> str | None:
        """Report a tool as found only when the test asked for it.

        Args:
            name: Executable name.
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            A fake absolute path, or None.
        """
        return f"/fake/{name}" if name in installed else None

    monkeypatch.setattr(shutil, "which", fake_which)
    return installed


@pytest.fixture
def crate(tmp_path: Path) -> Path:
    """Build a minimal Rust project: a manifest, a pinned toolchain, a source file.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository root.
    """
    # A subdirectory, so that a test taking both this and the Python ``repo`` fixture gets
    # two repositories rather than one repository with two manifests.
    root = tmp_path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n')
    (root / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "stable"\n')
    (root / "src" / "lib.rs").write_text("//! A crate.\n")
    return root


@pytest.fixture
def module(tmp_path: Path) -> Path:
    """Build a minimal Go module.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository root.
    """
    root = tmp_path / "module"
    root.mkdir()
    (root / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n")
    (root / "main.go").write_text("package main\n\nfunc main() {}\n")
    return root


def workspace(default: tuple[str, ...], **doctests: bool) -> str:
    """Return ``cargo metadata`` output for packages that do or do not have doctests.

    Args:
        default: The packages cargo selects without a flag.
        **doctests: Each package's name, and whether its one target has doctests.

    Returns:
        The JSON text cargo would print.
    """
    packages = [{"id": name, "name": name, "targets": [{"doctest": value}]} for name, value in doctests.items()]
    return json.dumps({"packages": packages, "workspace_default_members": list(default)})
