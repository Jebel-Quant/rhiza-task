"""The tasks in ``rhiza_task.tasks.rust``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import Failed, Measured
from rhiza_task.tasks import rust as rust_tasks

from ..conftest import Recorder
from .conftest import workspace


class TestRustGates:
    """rust.mk's recipes, as argument vectors."""

    def test_install_materialises_the_pinned_toolchain(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``rustup show`` is the provisioning step, despite reading like a query.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(rust_tasks, "have", lambda _: True)
        rust_tasks.install(Config.load(root=crate))
        assert recorder.find("rustup").flags == ["show"]
        assert recorder.find("cargo").flags == ["fetch", "--locked"]

    def test_install_without_rustup_says_where_to_get_it(self, crate: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A missing rustup is a failure with an address, not a stack trace.

        Args:
            crate: A Rust project root.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(rust_tasks, "have", lambda _: False)
        with pytest.raises(Failed, match=r"rustup\.rs"):
            rust_tasks.install(Config.load(root=crate))

    def test_install_falls_back_to_an_unlocked_fetch(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A crate with no committed lock file is still a crate.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(rust_tasks, "have", lambda _: True)
        recorder.codes = [0, 1]  # rustup show, then --locked fetch
        rust_tasks.install(Config.load(root=crate))
        assert [c.flags for c in recorder.calls if c.tool == "cargo"] == [["fetch", "--locked"], ["fetch"]]

    def test_test_runs_nextest_and_the_doctests(self, crate: Path, recorder: Recorder) -> None:
        """Nextest does not run doctests, and a doctest is a real test.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        recorder.outputs = [workspace(("demo",), demo=True)]
        rust_tasks.test(Config.load(root=crate))
        assert [c.flags for c in recorder.calls if c.kind == "tool"] == [
            ["nextest", "run", "--all-targets"],
            ["test", "--doc"],
        ]

    @pytest.mark.parametrize(
        ("metadata", "flags", "runs"),
        [
            pytest.param(workspace(("app",), app=False), (), False, id="binary-only"),
            pytest.param(workspace(("app", "core"), app=False, core=True), (), True, id="mixed-workspace"),
            pytest.param(workspace(("app",), app=False, core=True), (), False, id="library-not-selected"),
            pytest.param(workspace(("app",), app=False, core=True), ("--workspace",), True, id="workspace-flag"),
            pytest.param(workspace(("app",), app=False, core=True), ("-p", "core"), True, id="package-flag"),
            pytest.param('{"packages": [{"targets": [{"doctest": true}]}]}', (), True, id="older-cargo"),
        ],
    )
    def test_doctests_run_only_where_cargo_has_some(
        self, crate: Path, recorder: Recorder, metadata: str, flags: tuple[str, ...], runs: bool
    ) -> None:
        """``cargo test --doc`` fails without a library, so it is asked for only with one (#359).

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            metadata: What ``cargo metadata`` prints.
            flags: The configured ``cargo_flags``.
            runs: Whether the doctest command is expected.
        """
        recorder.outputs = [metadata]
        rust_tasks.test(Config.load(root=crate, cargo_flags=flags))
        assert (["test", "--doc", *flags] in [c.flags for c in recorder.calls]) is runs

    def test_a_crate_with_only_doctests_passes(self, crate: Path, recorder: Recorder) -> None:
        """Nextest finds nothing in it, and the doctests are its suite (#404).

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        recorder.codes = [rust_tasks.NEXTEST_NO_TESTS]
        recorder.outputs = [
            "src/lib.rs - one (line 4): test\n\n1 test, 0 benchmarks",
            workspace(("demo",), demo=True),
        ]
        rust_tasks.test(Config.load(root=crate, cargo_flags=("--all-features",)))
        assert [c.flags for c in recorder.calls if c.tool == "cargo"] == [
            ["nextest", "run", "--all-targets", "--all-features"],
            ["test", "--doc", "--all-features", "--", "--list"],
            ["metadata", "--no-deps", "--format-version", "1"],
            ["test", "--doc", "--all-features"],
        ]

    @pytest.mark.parametrize("status", [rust_tasks.NEXTEST_NO_TESTS, 100])
    def test_no_tests_at_all_and_a_failing_test_both_fail(self, crate: Path, recorder: Recorder, status: int) -> None:
        """The exception is for doctests, not for a crate that tests nothing.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            status: What nextest exits with.
        """
        recorder.codes = [status]
        recorder.outputs = ["0 tests, 0 benchmarks"]
        with pytest.raises(Failed, match="cargo nextest failed") as excinfo:
            rust_tasks.test(Config.load(root=crate))
        assert excinfo.value.code == status

    def test_coverage_writes_the_path_the_badge_reads(self, crate: Path, recorder: Recorder) -> None:
        """Cobertura XML at ``_tests/coverage.xml``, and the floor is the shared setting.

        The path is the contract, not a detail: it is what book.mk's badge step reads, so a
        crate gets a measured badge for the same reason a Python project does.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.coverage(Config.load(root=crate, coverage_fail_under=85))
        measure, report = (c.flags for c in recorder.calls)
        assert measure[:3] == ["llvm-cov", "nextest", "--all-targets"]
        assert measure[3:] == ["--fail-under-lines", "85", "--cobertura", "--output-path", "_tests/coverage.xml"]
        assert report == ["llvm-cov", "report", "--html", "--output-dir", "_tests/html-coverage"]

    @pytest.mark.parametrize(
        ("flags", "passed"),
        [
            (("--release", "--all-features"), ["--release"]),
            (("--locked", "-r"), ["-r"]),
            (("--target", "wasm32-wasip1", "--locked"), ["--target", "wasm32-wasip1"]),
            (("--target=wasm32-wasip1",), ["--target=wasm32-wasip1"]),
        ],
    )
    def test_the_html_report_looks_where_the_run_built(
        self, crate: Path, recorder: Recorder, flags: tuple[str, ...], passed: list[str]
    ) -> None:
        """The profile and target choose the build folder, so the report needs them too (#349).

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            flags: The configured ``cargo_flags``.
            passed: The ones the report is given.
        """
        rust_tasks.coverage(Config.load(root=crate, cargo_flags=flags))
        measure, report = (c.flags for c in recorder.calls)
        assert measure[3 : 3 + len(flags)] == list(flags)
        assert report == ["llvm-cov", "report", *passed, "--html", "--output-dir", "_tests/html-coverage"]

    def test_coverage_returns_the_files_the_cobertura_report_lists(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The count is read from the report llvm-cov wrote, and a stale one is never read (#236).

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        report = crate / "_tests" / "coverage.xml"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("stale")
        assert rust_tasks.coverage(Config.load(root=crate)) is None

        recorded = recorder.make("tool")

        def fake(*args: str, **kwargs: object) -> int:
            """Record the call, then write the report as ``--output-path`` asks.

            Args:
                *args: The tool name and its arguments.
                **kwargs: The keyword arguments.

            Returns:
                The recorder's canned exit status.
            """
            report.write_text('<class name="a" filename="src/lib.rs"/>')
            return recorded(*args, **kwargs)

        monkeypatch.setattr(rust_tasks, "tool", fake)
        assert rust_tasks.coverage(Config.load(root=crate)) == Measured(1, "file")

    def test_cargo_flags_reach_every_gate(self, crate: Path, recorder: Recorder) -> None:
        """``CARGO_FLAGS`` is a setting, not a per-recipe literal.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        cfg = Config.load(root=crate, cargo_flags=("--all-features",))
        rust_tasks.typecheck(cfg)
        assert recorder.find("cargo").flags == ["clippy", "--all-targets", "--all-features", "--", "-D", "warnings"]

    def test_docs_coverage_denies_missing_docs(self, crate: Path, recorder: Recorder) -> None:
        """Rustdoc has no percentage, so the floor is expressed as a denied lint.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.docs_coverage(Config.load(root=crate))
        call = recorder.find("cargo")
        assert call.flags == ["doc", "--no-deps"]
        assert "-D missing_docs" in call.kwargs["env"]["RUSTDOCFLAGS"]

    def test_cargo_tools_asks_for_every_pin(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A tool that is there may be another version, so binstall is always asked (#463).

        binstall is found in cargo's bin directory, which is often not on PATH.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            tmp_path: pytest's temporary directory.
        """
        cargo_bin = tmp_path / "cargo-bin"
        cargo_bin.mkdir()
        (cargo_bin / "cargo-binstall").touch()
        (cargo_bin / "cargo-nextest").touch()
        monkeypatch.setattr(rust_tasks, "_cargo_bin", lambda: cargo_bin)
        monkeypatch.setattr(rust_tasks, "have", lambda _: False)

        rust_tasks.cargo_tools(Config.load(root=crate))
        assert [c.flags for c in recorder.calls] == [
            ["binstall", "--no-confirm", "--locked", rust_tasks.CARGO_BINSTALL, *rust_tasks.CARGO_TOOLS]
        ]

    def test_cargo_tools_bootstraps_binstall_from_source(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Only binstall is built from source, because it is what installs the rest.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            tmp_path: pytest's temporary directory.
        """
        cargo_bin = tmp_path / "empty-cargo-bin"
        cargo_bin.mkdir()
        monkeypatch.setattr(rust_tasks, "_cargo_bin", lambda: cargo_bin)
        monkeypatch.setattr(rust_tasks, "have", lambda _: False)

        rust_tasks.cargo_tools(Config.load(root=crate))
        cargo = [c.flags for c in recorder.calls if c.tool == "cargo"]
        assert cargo[0] == ["install", rust_tasks.CARGO_BINSTALL, "--locked"]
        assert cargo[1][0] == "binstall"

    @pytest.mark.parametrize("spec", [rust_tasks.CARGO_BINSTALL, *rust_tasks.CARGO_TOOLS])
    def test_cargo_tools_are_pinned(self, spec: str) -> None:
        """A bare name takes the newest release, which can change a gate without a commit (#463).

        Args:
            spec: One tool, as binstall is given it.
        """
        assert re.fullmatch(r"cargo-[a-z-]+@\d+\.\d+\.\d+", spec)

    def test_security_checks_the_advisory_database(self, crate: Path, recorder: Recorder) -> None:
        """The Rust analogue of govulncheck: dependencies, not the crate's own source.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.security(Config.load(root=crate))
        assert recorder.find("cargo").flags == ["deny", "check", "advisories"]

    def test_license_checks_the_allow_list(self, crate: Path, recorder: Recorder) -> None:
        """The allow-list lives in deny.toml, which is why no ``license_fail_on`` appears here.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.license_(Config.load(root=crate))
        assert recorder.find("cargo").flags == ["deny", "check", "licenses"]

    def test_deps_reports_unused_dependencies(self, crate: Path, recorder: Recorder) -> None:
        """cargo-machete is the deptry of the Rust layer.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.deps(Config.load(root=crate))
        assert recorder.find("cargo").flags == ["machete"]

    def test_cargo_bin_follows_cargo_s_own_variables(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The two variables cargo reads, in cargo's order, then its default.

        Resolved rather than assumed, because the whole point of the probe is that this
        directory is often not on PATH.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: pytest's temporary directory.
        """
        monkeypatch.setenv("CARGO_INSTALL_ROOT", str(tmp_path / "install-root"))
        monkeypatch.setenv("CARGO_HOME", str(tmp_path / "home"))
        assert rust_tasks._cargo_bin() == tmp_path / "install-root" / "bin"

        monkeypatch.delenv("CARGO_INSTALL_ROOT")
        assert rust_tasks._cargo_bin() == tmp_path / "home" / "bin"

        monkeypatch.delenv("CARGO_HOME")
        assert rust_tasks._cargo_bin() == Path.home() / ".cargo" / "bin"

    def test_a_gate_without_a_manifest_skips(self, tmp_path: Path) -> None:
        """The guard is the manifest, because cargo finds the sources from it.

        Args:
            tmp_path: An empty directory pinned to the Rust layer.
        """
        cfg = Config.load(root=tmp_path, layers=("rust",))
        state = runner.run(["typecheck"], cfg)
        assert state.status_of("typecheck") is Status.SKIPPED
