"""The release half of the layer contract: ``dist-check`` and ``sbom`` in all three layers (#1847).

rhiza's release workflow runs these by name without knowing the language, so the contract is
the same as for the gates: one name, one engine per layer. Python's ``dist-check`` already
existed and has its own module of tests; this one covers what #1847 added -- ``dist-check``
for Rust and Go, and ``sbom`` everywhere.

As everywhere in this suite, no toolchain runs. Where a task reads back what its tool
wrote, the stand-in for the tool writes it, so the read-back is exercised for real.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import uv as uv_module
from rhiza_task.config import Config
from rhiza_task.spec import Failed, Measured, Skip, lookup
from rhiza_task.tasks import go as go_tasks
from rhiza_task.tasks import python as python_tasks
from rhiza_task.tasks import (
    rust,
)
from rhiza_task.tasks import rust as rust_tasks
from rhiza_task.tasks.reports import cyclonedx_documents

from ..conftest import Recorder

_SBOM = json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": []})


@pytest.fixture
def crate(tmp_path: Path) -> Path:
    """Build a minimal crate root.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository root.
    """
    root = tmp_path / "crate"
    root.mkdir()
    (root / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.3.1"\nlicense = "MIT"\n')
    return root


@pytest.fixture
def module(tmp_path: Path) -> Path:
    """Build a minimal Go module root.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository root.
    """
    root = tmp_path / "module"
    root.mkdir()
    (root / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n")
    return root


def _metadata(root: Path, *packages: dict[str, object]) -> str:
    """Return ``cargo metadata`` output for *packages*, with the target dir under *root*.

    Args:
        root: The workspace root.
        *packages: Package entries; ``manifest_path`` defaults to the root manifest.

    Returns:
        The JSON text cargo would print.
    """
    entries = [{"manifest_path": str(root / "Cargo.toml"), **p} for p in packages]
    return json.dumps({"packages": entries, "target_directory": str(root / "target")})


def _writing(recorded: Callable[..., int], *files: tuple[Path, str]) -> Callable[..., int]:
    """Wrap a recorder stand-in so the call also writes *files*, as the real tool would.

    Args:
        recorded: The recorder's stand-in for the entry point.
        *files: ``(path, text)`` pairs to write when called.

    Returns:
        A stand-in with the same shape.
    """

    def fake(*args: str, **kwargs: object) -> int:
        """Write the files, then record the call.

        Args:
            *args: The tool name and its arguments.
            **kwargs: The keyword arguments.

        Returns:
            The recorder's canned exit status.
        """
        for path, text in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return recorded(*args, **kwargs)

    return fake


def _runs(recorder: Recorder, name: str) -> list[list[str]]:
    """Return the flags of every *run* of *name*, leaving out ``capture`` calls such as ``cargo metadata``.

    Args:
        recorder: The command recorder.
        name: The tool name.

    Returns:
        One flag list per recorded ``tool`` call of *name*.
    """
    return [c.flags for c in recorder.calls if c.kind == "tool" and c.tool == name]


class TestTheContract:
    """Every layer answers the same two names."""

    @pytest.mark.parametrize("layer", ["python", "rust", "go"])
    @pytest.mark.parametrize("name", ["dist-check", "sbom"])
    def test_each_layer_registers_the_release_tasks(self, layer: str, name: str) -> None:
        """The release workflow calls these by name, whatever the language.

        Args:
            layer: The language layer.
            name: The task name.
        """
        assert lookup(f"{layer}:{name}").layer == layer


class TestRustDistCheck:
    """``cargo package``, and what it must leave in ``dist/``."""

    def test_packages_into_dist_and_counts_the_crates(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The .crate cargo wrote is copied to dist/, and a stale one there is removed first.

        Args:
            crate: A crate root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1", "license": "MIT"}))
        (crate / "dist").mkdir()
        (crate / "dist" / "demo-0.3.0.crate").write_text("stale")
        built = crate / "target" / "package" / "demo-0.3.1.crate"
        monkeypatch.setattr(rust_tasks, "tool", _writing(recorder.make("tool"), (built, "crate")))

        assert rust_tasks.dist_check(Config.load(root=crate)) == Measured(1, "crate")
        assert sorted(p.name for p in (crate / "dist").iterdir()) == ["demo-0.3.1.crate"]
        assert _runs(recorder, "cargo") == [["package", "-p", "demo"]]

    def test_locked_only_with_a_committed_lock_file(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A library without Cargo.lock is legitimate; --locked would refuse to create one.

        Args:
            crate: A crate root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        (crate / "Cargo.lock").write_text("")
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1", "license": "MIT"}))
        built = crate / "target" / "package" / "demo-0.3.1.crate"
        monkeypatch.setattr(rust_tasks, "tool", _writing(recorder.make("tool"), (built, "crate")))
        rust_tasks.dist_check(Config.load(root=crate, cargo_flags=("--all-features",)))
        assert _runs(recorder, "cargo") == [["package", "-p", "demo", "--locked", "--all-features"]]

    @pytest.mark.parametrize("lock_file", [True, False])
    def test_flags_cargo_package_refuses_are_left_out(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, lock_file: bool
    ) -> None:
        """``--locked`` may appear once, and there is no profile to choose (#349).

        Args:
            crate: A crate root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            lock_file: Whether the crate has a ``Cargo.lock``.
        """
        if lock_file:
            (crate / "Cargo.lock").write_text("")
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1", "license": "MIT"}))
        built = crate / "target" / "package" / "demo-0.3.1.crate"
        monkeypatch.setattr(rust_tasks, "tool", _writing(recorder.make("tool"), (built, "crate")))
        rust_tasks.dist_check(Config.load(root=crate, cargo_flags=("--release", "--locked", "-r")))
        assert _runs(recorder, "cargo") == [["package", "-p", "demo", "--locked"]]

    def test_the_task_selects_the_packages_itself(self) -> None:
        """``--workspace`` would package the unpublished members too, whatever ``-p`` says (#433)."""
        flags = ("--workspace", "--exclude", "tools", "--all", "--exclude=other", "--all-features")
        assert rust_tasks._package_flags(flags, locked=False) == ["--all-features"]

    def test_unpublished_packages_are_left_out(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``publish = false`` is cargo's ``"publish": []``; that member is not released.

        Args:
            crate: A crate root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        recorder.outputs.append(
            _metadata(
                crate,
                {"name": "demo", "version": "0.3.1", "license_file": "LICENSE"},
                {"name": "xtask", "version": "0.0.0", "publish": []},
            )
        )
        built = crate / "target" / "package" / "demo-0.3.1.crate"
        monkeypatch.setattr(rust_tasks, "tool", _writing(recorder.make("tool"), (built, "crate")))
        assert rust_tasks.dist_check(Config.load(root=crate)) == Measured(1, "crate")
        assert "xtask" not in _runs(recorder, "cargo")[0]

    def test_nothing_publishable_skips(self, crate: Path, recorder: Recorder) -> None:
        """Every member unpublished is a skip, which --strict turns into a failed release.

        Args:
            crate: A crate root.
            recorder: The command recorder.
        """
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1", "publish": []}))
        with pytest.raises(Skip, match="publish = false"):
            rust_tasks.dist_check(Config.load(root=crate))

    def test_a_crate_without_a_licence_fails_before_packaging(self, crate: Path, recorder: Recorder) -> None:
        """crates.io refuses it; finding out at publish time is after the tag.

        Args:
            crate: A crate root.
            recorder: The command recorder.
        """
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1"}))
        with pytest.raises(Failed, match="no license or license-file in: demo"):
            rust_tasks.dist_check(Config.load(root=crate))
        assert _runs(recorder, "cargo") == []

    def test_a_crate_cargo_did_not_write_fails(self, crate: Path, recorder: Recorder) -> None:
        """An exit status of 0 is not the same as a package on disk.

        Args:
            crate: A crate root.
            recorder: The command recorder.
        """
        recorder.outputs.append(_metadata(crate, {"name": "demo", "version": "0.3.1", "license": "MIT"}))
        with pytest.raises(Failed, match=r"did not write demo-0\.3\.1\.crate"):
            rust_tasks.dist_check(Config.load(root=crate))

    @pytest.mark.parametrize("output", ["", "not json", "[]", '{"no": "packages"}'])
    def test_unreadable_metadata_fails(self, crate: Path, recorder: Recorder, output: str) -> None:
        """Without metadata there is no way to know what should have been packaged.

        Args:
            crate: A crate root.
            recorder: The command recorder.
            output: What cargo metadata printed.
        """
        recorder.outputs.append(output)
        with pytest.raises(Failed, match="cargo metadata failed"):
            rust_tasks.dist_check(Config.load(root=crate))


class TestRustSbom:
    """cargo-cyclonedx, one document per package."""

    def test_counts_the_documents_written_next_to_each_manifest(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A stale document is removed first, so only this run's output counts.

        Args:
            crate: A crate root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        member = crate / "member"
        member.mkdir()
        (member / "sbom.cdx.json").write_text(_SBOM)
        recorder.outputs.append(
            _metadata(
                crate,
                {"name": "demo", "version": "0.3.1"},
                {"name": "member", "version": "0.1.0", "manifest_path": str(member / "Cargo.toml")},
            )
        )
        monkeypatch.setattr(rust_tasks, "tool", _writing(recorder.make("tool"), (crate / "sbom.cdx.json", _SBOM)))
        assert rust_tasks.sbom(Config.load(root=crate)) == Measured(1, "SBOM")
        assert _runs(recorder, "cargo") == [["cyclonedx", "--format", "json", "--override-filename", "sbom.cdx"]]


class TestGoReleaseTasks:
    """Go releases source, so dist-check verifies and builds rather than packages."""

    def test_dist_check_verifies_builds_and_counts_packages(self, module: Path, recorder: Recorder) -> None:
        """The flags precede ./...: go stops reading flags at the first package pattern.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        recorder.outputs.append("example.com/demo\nexample.com/demo/internal/version")
        result = go_tasks.dist_check(Config.load(root=module, go_flags=("-tags=integration",)))
        assert result == Measured(2, "package")
        assert _runs(recorder, "go") == [["mod", "verify"], ["build", "-tags=integration", "./..."]]
        assert recorder.calls[-1].kind == "capture"
        assert recorder.calls[-1].args == ("go", "list", "-tags=integration", "./...")
        assert not (module / "dist").exists()

    def test_dist_check_with_no_packages_measures_nothing(self, module: Path, recorder: Recorder) -> None:
        """A ./... that matches nothing is a zero, which the runner turns into a skip.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        assert go_tasks.dist_check(Config.load(root=module)) == Measured(0, "package")

    def test_sbom_describes_the_module_graph(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``mod``, not ``app``: a library has no main package to describe.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "tool", _writing(recorder.make("tool"), (module / "sbom.cdx.json", _SBOM)))
        assert go_tasks.sbom(Config.load(root=module)) == Measured(1, "SBOM")
        tool = str(module / "bin" / "cyclonedx-gomod")
        assert recorder.calls[-1].args == (tool, "mod", "-json", "-output", "sbom.cdx.json")

    def test_go_tools_provisions_the_sbom_generator(self) -> None:
        """Sbom's tool is installed the way every other Go tool is."""
        assert any("cyclonedx-gomod" in spec for spec in go_tasks.GO_TOOLS)


class TestPythonSbom:
    """cyclonedx-py, pointed at the project's environment rather than its own."""

    def test_names_the_synced_environment(
        self, tmp_path: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without the path, cyclonedx-py describes uvx's environment, not the project's.

        Args:
            tmp_path: A project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(python_tasks, "uvx", _writing(recorder.make("uvx"), (tmp_path / "sbom.cdx.json", _SBOM)))
        assert python_tasks.sbom(Config.load(root=tmp_path)) == Measured(1, "SBOM")
        call = recorder.find("cyclonedx-py")
        assert call.flags[-1] == str(tmp_path / ".venv")
        assert call.kwargs["from_"] == python_tasks.CYCLONEDX_PY

    def test_a_generator_that_wrote_nothing_measures_nothing(self, tmp_path: Path, recorder: Recorder) -> None:
        """Exit 0 with no file is the case --strict exists for.

        Args:
            tmp_path: A project root.
            recorder: The command recorder.
        """
        (tmp_path / "sbom.cdx.json").write_text(_SBOM)
        assert python_tasks.sbom(Config.load(root=tmp_path)) == Measured(0, "SBOM")


class TestPlumbing:
    """The two helpers the tasks above added."""

    def test_uvx_names_the_providing_package(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """``--from`` lands after the extras and before the command it provides.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Working directory.
        """
        seen: list[list[str]] = []
        monkeypatch.setattr(uv_module, "_bin", lambda name, _var: f"/fake/{name}")
        monkeypatch.setattr(uv_module, "_run", lambda argv, _cwd, _env: seen.append(argv) or 0)
        uv_module.uvx("cyclonedx-py", "--version", cwd=tmp_path, withs=("x",), from_="cyclonedx-bom>=7,<8")
        assert seen == [["/fake/uvx", "--with", "x", "--from", "cyclonedx-bom>=7,<8", "cyclonedx-py", "--version"]]

    def test_a_json_document_that_is_not_an_sbom_does_not_count(self, tmp_path: Path) -> None:
        """Valid JSON is not enough; it has to say it is CycloneDX.

        Args:
            tmp_path: Scratch directory.
        """
        other = tmp_path / "other.json"
        other.write_text('{"bomFormat": "SPDX"}')
        listing = tmp_path / "list.json"
        listing.write_text("[1, 2]")
        assert cyclonedx_documents([other, listing]) == Measured(0, "SBOM")


@pytest.mark.parametrize("declared", [{"license": "MIT"}, {"license_file": "COPYING"}])
def test_rust_dist_check_names_either_form_of_licence(
    cfg: Config,
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    declared: dict[str, str],
) -> None:
    """A crate declares an expression or a file, and the line shows the one it has.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
        declared: The licence entry in cargo's metadata.
    """
    package = {"name": "demo", "version": "0.1.0", **declared}
    monkeypatch.setattr(rust, "_metadata", lambda _: {"target_directory": str(cfg.root / "target")})
    monkeypatch.setattr(rust, "_publishable", lambda _: [package])
    (cfg.root / "target" / "package").mkdir(parents=True)
    (cfg.root / "target" / "package" / "demo-0.1.0.crate").touch()
    rust.dist_check(cfg)
    assert f"demo-0.1.0.crate: license {next(iter(declared.values()))}\n" in capsys.readouterr().out
