"""The three language layers: detection, resolution, and each engine's argument vectors.

The make layer answered "which ``test`` is this?" at sync time, by copying exactly one of
python.mk, rust.mk and go.mk into a repository. A pinned CLI carries all three at once, so
the question moved to runtime and these tests are what pin the answer down: a crate gets
cargo, a module gets go, and a repository with both manifests gets one gate set rather
than an ambiguity.

As everywhere else in this suite, no toolchain is run -- ``cargo``, ``go`` and ``rustup``
are recorded through the same fixture that stands in for uv, and the argument vectors are
the contract rust.mk and go.mk expressed in shell.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config, detect_layers, rhiza_checks_for
from rhiza_task.runner import Status
from rhiza_task.spec import REGISTRY, Failed, Measured, lookup
from rhiza_task.tasks import go as go_tasks
from rhiza_task.tasks import rust as rust_tasks

from ..conftest import Recorder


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


def _workspace(default: tuple[str, ...], **doctests: bool) -> str:
    """Return ``cargo metadata`` output for packages that do or do not have doctests.

    Args:
        default: The packages cargo selects without a flag.
        **doctests: Each package's name, and whether its one target has doctests.

    Returns:
        The JSON text cargo would print.
    """
    packages = [{"id": name, "name": name, "targets": [{"doctest": value}]} for name, value in doctests.items()]
    return json.dumps({"packages": packages, "workspace_default_members": list(default)})


class TestDetection:
    """Which layers a repository belongs to, and what follows from that."""

    def test_the_manifest_decides(self, tmp_path: Path) -> None:
        """Each layer is detected by the file its own toolchain looks for.

        Args:
            tmp_path: An empty directory, filled per case.
        """
        assert detect_layers(tmp_path) == ("python",)
        (tmp_path / "go.mod").touch()
        assert detect_layers(tmp_path) == ("go",)
        (tmp_path / "Cargo.toml").touch()
        assert detect_layers(tmp_path) == ("rust", "go")
        (tmp_path / "pyproject.toml").touch()
        assert detect_layers(tmp_path) == ("python", "rust", "go")

    def test_layers_can_be_pinned(self, crate: Path) -> None:
        """A repository carrying two manifests can name the layer it wants.

        This is the successor to "only one language layer is ever synced into a repo":
        detection is the default, not the mechanism.

        Args:
            crate: A Rust project root.
        """
        (crate / "pyproject.toml").write_text('[project]\nname = "d"\nversion = "0"\n')
        assert Config.load(root=crate).layers == ("python", "rust")

        (crate / "pyproject.toml").write_text(
            '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\nlayers = ["rust"]\n'
        )
        assert Config.load(root=crate).layers == ("rust",)

    def test_an_unknown_layer_is_a_configuration_error(self, tmp_path: Path) -> None:
        """A typo names itself rather than silently resolving to no gates.

        Args:
            tmp_path: The repository root.
        """
        with pytest.raises(ValueError, match="unknown layer"):
            Config.load(root=tmp_path, layers=("rustt",))

    def test_the_check_set_follows_the_layers(self, crate: Path, module: Path) -> None:
        """``RHIZA_CHECKS`` is derived per layer, replacing the make accumulator.

        Each language fragment appended its own check with ``RHIZA_CHECKS +=``, which
        worked only because of include order. Here the same set falls out of the layers.

        Args:
            crate: A Rust project root.
            module: A Go module root.
        """
        rust = Config.load(root=crate).rhiza_checks
        assert "pytest_rhiza.checks.test_cargo_toml" in rust
        assert "pytest_rhiza.checks.test_pyproject" not in rust
        assert "pytest_rhiza.checks.test_readme" in rust

        assert "pytest_rhiza.checks.test_go_module" in Config.load(root=module).rhiza_checks

        both = rhiza_checks_for(("python", "rust"))
        assert both.count("pytest_rhiza.checks.test_readme") == 1
        assert both[-1] == "pytest_rhiza.checks.test_cargo_toml"

    def test_an_explicit_check_set_still_wins(self, crate: Path) -> None:
        """Deriving the default does not take the setting away.

        Args:
            crate: A Rust project root.
        """
        cfg = Config.load(root=crate, rhiza_checks=("pytest_rhiza.checks.test_readme",))
        assert cfg.rhiza_checks == ("pytest_rhiza.checks.test_readme",)


class TestResolution:
    """Which task a bare name reaches, given a repository's layers."""

    def test_the_same_name_reaches_a_different_engine(self, crate: Path, repo: Path) -> None:
        """``test`` is pytest in a Python project and nextest in a crate.

        Args:
            crate: A Rust project root.
            repo: A Python project root.
        """
        assert lookup("test", Config.load(root=crate).layers).layer == "rust"
        assert lookup("test", Config.load(root=repo).layers).layer == "python"

    def test_a_qualified_name_reaches_the_layer_that_did_not_win(self, repo: Path) -> None:
        """``rust:test`` is how the other layer is addressed at all.

        Args:
            repo: A Python project root.
        """
        assert lookup("rust:test", Config.load(root=repo).layers).layer == "rust"
        assert lookup("nonsense:test", ()) is None

    def test_a_neutral_task_answers_everywhere(self, crate: Path) -> None:
        """``fmt`` and ``todos`` belong to no layer, which is what ``core`` was.

        Args:
            crate: A Rust project root.
        """
        layers = Config.load(root=crate).layers
        assert lookup("fmt", layers).layer is None
        assert lookup("todos", layers).layer is None

    def test_the_runner_runs_one_task_for_two_spellings(
        self, crate: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``test`` and ``rust:test`` in one invocation are one task, not two.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(rust_tasks, "have", lambda _: True)
        recorder.outputs = [_workspace(("demo",), demo=True)]
        state = runner.run(["rust:test", "test"], Config.load(root=crate))
        # `setup` leads because every layer's `install` names it -- the repo-owned
        # environment hook, which skips here since the crate ships none. Spelled out rather
        # than sliced off, so that a prerequisite silently disappearing still fails this.
        assert [r.name for r in state.results] == ["setup", "install", "cargo-tools", "test"]
        # One `test`, not two: `install` and `cargo-tools` ran once each, and the two
        # spellings of the gate itself resolved to the same registry key.
        cargo = [c.flags[0] for c in recorder.calls if c.tool == "cargo" and c.kind == "tool"]
        assert cargo == ["fetch", "binstall", "nextest", "test"]

    def test_an_unknown_task_names_itself(self, module: Path) -> None:
        """A Python-only gate requested in a Go module is an unknown task, not a silent pass.

        Args:
            module: A Go module root.
        """
        with pytest.raises(KeyError, match="unknown task: benchmark"):
            runner.run(["benchmark"], Config.load(root=module))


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
        recorder.outputs = [_workspace(("demo",), demo=True)]
        rust_tasks.test(Config.load(root=crate))
        assert [c.flags for c in recorder.calls if c.kind == "tool"] == [
            ["nextest", "run", "--all-targets"],
            ["test", "--doc"],
        ]

    @pytest.mark.parametrize(
        ("metadata", "flags", "runs"),
        [
            pytest.param(_workspace(("app",), app=False), (), False, id="binary-only"),
            pytest.param(_workspace(("app", "core"), app=False, core=True), (), True, id="mixed-workspace"),
            pytest.param(_workspace(("app",), app=False, core=True), (), False, id="library-not-selected"),
            pytest.param(_workspace(("app",), app=False, core=True), ("--workspace",), True, id="workspace-flag"),
            pytest.param(_workspace(("app",), app=False, core=True), ("-p", "core"), True, id="package-flag"),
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
            _workspace(("demo",), demo=True),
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


def _profile(module: Path, *blocks: str) -> None:
    """Write the coverage profile ``go test -coverprofile`` would.

    Args:
        module: A Go module root.
        *blocks: Its lines after the mode: position, statements, runs.
    """
    (module / "_tests").mkdir(exist_ok=True)
    (module / go_tasks.COVERAGE_PROFILE).write_text("\n".join(("mode: atomic", *blocks)) + "\n")


class TestGoGates:
    """go.mk's recipes, as argument vectors."""

    def test_install_downloads_the_module(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``go mod download``, and no rustup analogue: go.mod pins its own toolchain.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: True)
        go_tasks.install(Config.load(root=module))
        assert recorder.find("go").flags == ["mod", "download"]

    def test_test_runs_with_the_race_detector(self, module: Path, recorder: Recorder) -> None:
        """``-race -shuffle=on`` is go.mk's default, and a setting rather than a literal.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.test(Config.load(root=module))
        assert recorder.find("go").flags == ["test", "./...", "-race", "-shuffle=on"]

    def test_licence_ignores_the_module_itself(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without ``--ignore $(go list -m)`` the gate fails a fresh project on itself.

        Found by rhiza's e2e suite rather than by a dry run: go-licenses walks the
        project's own packages alongside its dependencies, and a freshly synced project has
        no LICENSE of its own.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "example.com/demo")
        monkeypatch.setattr(go_tasks.shutil, "which", lambda _: None)
        go_tasks.license_(Config.load(root=module))
        call = recorder.calls[-1]
        assert call.tool.endswith("go-licenses")
        assert call.flags == ["check", "./...", "--ignore", "example.com/demo"]

    def test_licence_ignores_every_module_of_a_workspace(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """In a ``go.work`` workspace ``go list -m`` prints one module per line (#422).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "example.com/a\nexample.com/b")
        go_tasks.license_(Config.load(root=module))
        assert recorder.calls[-1].flags[-2:] == ["--ignore", "example.com/a,example.com/b"]

    def test_licence_warns_rather_than_guessing(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unreadable module path is reported; the gate still runs.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "")
        go_tasks.license_(Config.load(root=module))
        assert "could not read the module path" in capsys.readouterr().out
        assert recorder.calls[-1].flags == ["check", "./..."]

    def test_coverage_converts_and_enforces_the_floor(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The profile is measured, converted to Cobertura, and checked against the floor.

        ``go test`` has no ``--fail-under``, so the total is added up from the profile.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 934 1", "demo/a.go:6.1,7.2 66 0")
        go_tasks.coverage(Config.load(root=module, coverage_fail_under=90))
        measure = recorder.calls[0].flags
        assert measure[:4] == ["test", "./...", "-covermode=atomic", "-coverprofile=_tests/coverage.out"]
        assert recorder.calls[1].flags == [
            "tool",
            "cover",
            "-html=_tests/coverage.out",
            "-o",
            "_tests/html-coverage/index.html",
        ]
        assert "93.4%" in capsys.readouterr().out

    def test_coverage_returns_the_files_the_cobertura_report_lists(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The converted report is counted once the floor is met.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """

        def convert(cfg: Config, profile: Path, target: Path) -> None:
            """Write the Cobertura XML gocover-cobertura would.

            Args:
                cfg: Unused.
                profile: Unused.
                target: Where to write it.
            """
            target.write_text('<class name="m" filename="m.go"/><class name="n" filename="n.go"/>')

        monkeypatch.setattr(go_tasks, "_cobertura", convert)
        _profile(module, "demo/m.go:3.1,5.2 1 1")
        assert go_tasks.coverage(Config.load(root=module)) == Measured(2, "file")

    def test_coverage_below_the_floor_fails(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A measured number below the floor is a red gate, as it is in the other layers.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 41 1", "demo/a.go:6.1,7.2 59 0")
        with pytest.raises(Failed, match="below the 90% floor"):
            go_tasks.coverage(Config.load(root=module, coverage_fail_under=90))

    @pytest.mark.parametrize(
        ("blocks", "total"),
        [
            pytest.param(("a.go:1.1,2.2 2503 1", "a.go:3.1,4.2 1 0"), 100 * 2503 / 2504, id="not rounded"),
            pytest.param(("a.go:1.1,2.2 3 1", "a.go:1.1,2.2 3 0", "b.go:1.1,2.2 1 0"), 75.0, id="block listed twice"),
            pytest.param((), 0.0, id="no statements"),
        ],
    )
    def test_the_total_is_exact(self, module: Path, blocks: tuple[str, ...], total: float) -> None:
        """``go tool cover`` rounds to one decimal, which let 99.96 pass a floor of 100 (#403).

        Args:
            module: A Go module root.
            blocks: The profile's blocks.
            total: The percentage they add up to.
        """
        _profile(module, *blocks)
        assert go_tasks._total_coverage(module / go_tasks.COVERAGE_PROFILE) == total

    def test_a_near_miss_is_not_reported_as_the_floor(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The message is rounded down, so it never says that 100.0% is below 100%.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "a.go:1.1,2.2 2503 1", "a.go:3.1,4.2 1 0")
        with pytest.raises(Failed, match=r"coverage 99\.9% is below the 100% floor"):
            go_tasks.coverage(Config.load(root=module, coverage_fail_under=100))

    def test_an_unreadable_total_fails(self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
        """No total means the floor cannot be checked, which is not a pass (#465).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        with pytest.raises(Failed, match=r"could not read a total from _tests/coverage\.out"):
            go_tasks.coverage(Config.load(root=module))

    def test_a_malformed_total_reads_as_no_total(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A profile whose numbers will not parse is the same miss as no profile.

        Guessing a number would be worse than failing.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 - 1")
        with pytest.raises(Failed, match="so the floor cannot be checked"):
            go_tasks.coverage(Config.load(root=module))

    def test_the_cobertura_conversion_is_a_pipe(self, module: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """gocover-cobertura reads stdin and writes stdout, and still runs without a shell.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        seen: dict[str, object] = {}

        def fake_call(argv: list[str], **kwargs: object) -> int:
            """Record the conversion invocation.

            Args:
                argv: The argument vector.
                **kwargs: The redirection handles.

            Returns:
                Zero.
            """
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return 0

        monkeypatch.setattr(go_tasks.subprocess, "call", fake_call)
        reports = module / "_tests"
        reports.mkdir()
        (reports / "coverage.out").write_text("mode: atomic\n")
        go_tasks._cobertura(Config.load(root=module), reports / "coverage.out", reports / "coverage.xml")
        assert seen["argv"][0].endswith("gocover-cobertura")
        assert seen["kwargs"]["stdin"].name.endswith("coverage.out")
        assert (reports / "coverage.xml").is_file()

    def test_deps_needs_no_tool_at_all(self, module: Path, recorder: Recorder) -> None:
        """``go mod tidy -diff`` is both halves of deptry's job in one command.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.deps(Config.load(root=module))
        assert recorder.find("go").flags == ["mod", "tidy", "-diff"]

    def test_go_tools_installs_into_the_repository(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GOBIN is the repo's ``bin/``, so a gate never depends on a global GOPATH.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        go_tasks.go_tools(Config.load(root=module))
        asked, *installs = recorder.calls
        assert asked.flags == ["version", "-m", str(module / "bin")]
        assert [c.flags for c in installs] == [["install", spec] for spec in go_tasks.GO_TOOLS]
        assert all(c.kwargs["env"] == {"GOBIN": str(module / "bin")} for c in installs)

    @pytest.mark.parametrize("spec", go_tasks.GO_TOOLS)
    def test_go_tools_are_pinned(self, spec: str) -> None:
        """``@latest`` lets a tool release change a gate without a commit (jebel-quant/rhiza#2029).

        Args:
            spec: One ``go install`` argument.
        """
        assert re.fullmatch(r"[^@]+@v\d+\.\d+\.\d+", spec)

    def test_go_tools_replaces_another_version_and_skips_a_match(self, module: Path, recorder: Recorder) -> None:
        """A checkout kept the old version of a tool after its pin changed (#474).

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        outdated, *current = go_tasks.GO_TOOLS
        built = [f"{outdated.split('@')[0]}@v0.0.1", *current]
        recorder.outputs = ["\n".join(self.version_report(spec) for spec in built)]
        go_tasks.go_tools(Config.load(root=module))
        assert [c.flags for c in recorder.calls[1:]] == [["install", outdated]]

    @staticmethod
    def version_report(spec: str) -> str:
        """Return what ``go version -m`` prints for one binary, cut to its first lines.

        Args:
            spec: The ``package@version`` it was built from.

        Returns:
            The lines, with a dependency whose version is not the tool's.
        """
        package, version = spec.split("@")
        return (
            f"bin/tool: go1.26.5\n\tpath\t{package}\n\tmod\tthe.module\t{version}\th1:x=\n"
            "\tdep\ta.b/other\tv9.9.9\th1:y=\n\tbuild\t-compiler=gc"
        )

    def test_the_go_tools_are_the_ones_the_gates_run(self) -> None:
        """The list is read from a file now, so an entry lost there has to fail here."""
        assert {spec.split("@")[0] for spec in go_tasks.GO_TOOLS} == {
            "github.com/CycloneDX/cyclonedx-gomod/cmd/cyclonedx-gomod",
            "github.com/boumenot/gocover-cobertura",
            "github.com/fzipp/gocyclo/cmd/gocyclo",
            "github.com/golangci/golangci-lint/v2/cmd/golangci-lint",
            "github.com/google/go-licenses/v2",
            "github.com/mgechev/revive",
            "golang.org/x/vuln/cmd/govulncheck",
        }

    def test_a_tool_takes_the_version_of_the_module_that_holds_it(self) -> None:
        """The longest module path wins, and a shared prefix is not containment."""
        manifest = (
            "module x\n\ntool (\n\ta.b/c/v2/cmd/t\n)\n\n"
            "require (\n\ta.b/c v1.0.0\n\ta.b/c/v2 v2.3.4 // indirect\n\ta.b/c/v2/cmd/tt v9.9.9\n)\n"
        )
        assert go_tasks._pinned_tools(manifest) == ("a.b/c/v2/cmd/t@v2.3.4",)

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [("module x\n", "no tool block"), ("tool (\n\ta.b/c\n)\n", "no required module provides a.b/c")],
    )
    def test_an_unreadable_tools_module_is_an_error(self, manifest: str, message: str) -> None:
        """An empty list would install nothing and leave each gate to fail on a missing binary.

        Args:
            manifest: A ``go.mod`` that pins no tool.
            message: What the error says.
        """
        with pytest.raises(ValueError, match=message):
            go_tasks._pinned_tools(manifest)

    def test_dependabot_watches_the_go_tools(self) -> None:
        """The ``go.mod`` exists for dependabot, so a moved file must move there too."""
        root = Path(__file__).resolve().parents[2]
        config = (root / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        folder = go_tasks.GO_TOOLS_MODULE.resolve().parent.relative_to(root).as_posix()
        assert f"package-ecosystem: gomod\n    directory: /{folder}\n" in config

    def test_the_pinned_tool_runs_whatever_is_on_path(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tool of the same name on PATH may be any version, so ``bin/`` wins (#434).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks.shutil, "which", lambda name: f"/usr/local/bin/{name}")
        go_tasks.security(Config.load(root=module))
        assert recorder.calls[-1].tool == str(module / "bin" / "govulncheck")

    def test_install_without_go_says_where_to_get_it(self, module: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A missing toolchain is a failure with an address, as the Rust layer does it.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: False)
        with pytest.raises(Failed, match=r"go\.dev"):
            go_tasks.install(Config.load(root=module))

    def test_install_warns_when_there_is_no_module_file(
        self,
        tmp_path: Path,
        recorder: Recorder,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """No go.mod means nothing to download -- a warning, not a download of nothing.

        Args:
            tmp_path: An empty directory pinned to the Go layer.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: True)
        go_tasks.install(Config.load(root=tmp_path, layers=("go",)))
        assert "no go.mod" in capsys.readouterr().out
        assert recorder.calls == []

    def test_typecheck_vets_then_lints(self, module: Path, recorder: Recorder) -> None:
        """The compiler already type-checks, so this layer's ``typecheck`` is vet plus lint.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.typecheck(Config.load(root=module))
        assert [(c.tool, c.flags) for c in recorder.calls] == [
            ("go", ["vet", "./..."]),
            (str(module / "bin" / "golangci-lint"), ["run"]),
        ]

    def test_typecheck_passes_the_configured_go_flags(self, module: Path, recorder: Recorder) -> None:
        """``go_flags`` reaches vet, before the pattern that ends its flags (#342).

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.typecheck(Config.load(root=module, go_flags=("-tags=integration",)))
        assert recorder.find("go").flags == ["vet", "-tags=integration", "./..."]

    def test_docs_coverage_sets_the_exit_status(self, module: Path, recorder: Recorder) -> None:
        """Undocumented exports are revive's job, and ``-set_exit_status`` makes it a gate.

        Without that flag revive prints its findings and exits 0, which is a report rather
        than a gate.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.docs_coverage(Config.load(root=module))
        assert recorder.calls[-1].flags == ["-config", "revive.toml", "-set_exit_status", "./..."]

    def test_a_failed_cobertura_conversion_propagates_its_status(
        self, module: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The one recipe that needs a pipe still reports the converter's own status.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        reports = module / "_tests"
        reports.mkdir()
        profile = reports / "coverage.out"
        profile.write_text("mode: atomic\n")

        monkeypatch.setattr(go_tasks.shutil, "which", lambda name: f"/usr/local/bin/{name}")
        monkeypatch.setattr(go_tasks.subprocess, "call", lambda *a, **k: 2)
        with pytest.raises(Failed, match="gocover-cobertura failed") as excinfo:
            go_tasks._cobertura(Config.load(root=module), profile, reports / "coverage.xml")
        assert excinfo.value.code == 2

    def test_a_converter_that_cannot_be_started_is_a_failure(
        self, module: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One built for another machine, say, and left in ``bin/`` (#491).

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """

        def refuse(*_args: object, **_kwargs: object) -> None:
            """Stand in for the system refusing to run a file.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError(13, "Permission denied")

        profile = module / "coverage.out"
        profile.write_text("mode: atomic\n")
        monkeypatch.setattr(go_tasks.subprocess, "call", refuse)
        with pytest.raises(Failed, match=r"^gocover-cobertura cannot be started: ") as excinfo:
            go_tasks._cobertura(Config.load(root=module), profile, module / "coverage.xml")
        assert excinfo.value.code == 126


class TestLayerComplexity:
    """``go:complexity`` and ``rust:complexity``: ``complexity_max`` outside Python (#245)."""

    def test_go_runs_gocyclo_over_the_ceiling(self, module: Path, recorder: Recorder) -> None:
        """The whole module goes to gocyclo, with ``complexity_max`` as its ``-over``.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.complexity(Config.load(root=module, complexity_max=12))
        call = recorder.calls[-1]
        assert call.tool == str(module / "bin" / "gocyclo")
        assert call.kind == "tool"
        assert call.flags == ["-over", "12", "."]

    def test_go_tools_provisions_gocyclo(self) -> None:
        """``go-tools`` installs what the gate runs."""
        assert any(spec.startswith("github.com/fzipp/gocyclo/cmd/gocyclo@") for spec in go_tasks.GO_TOOLS)

    def test_rust_denies_cognitive_complexity_with_the_threshold_in_the_environment(
        self, crate: Path, recorder: Recorder
    ) -> None:
        """The nursery lint is denied by name, and the ceiling arrives via ``CLIPPY_CONF_DIR``.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        rust_tasks.complexity(Config.load(root=crate, complexity_max=9))
        call = recorder.find("cargo")
        assert call.flags == ["clippy", "--all-targets", "--", "-D", "clippy::cognitive_complexity"]
        folder = crate / rust_tasks.CLIPPY_CONF_FOLDER
        assert call.kwargs["env"] == {"CLIPPY_CONF_DIR": str(folder)}
        assert (folder / "clippy.toml").read_text() == "cognitive-complexity-threshold = 9\n"
        assert not (crate / "clippy.toml").exists()

    def test_rust_keeps_the_crates_own_clippy_settings(self, crate: Path, recorder: Recorder) -> None:
        """``CLIPPY_CONF_DIR`` replaces the crate's file, so its settings are carried over.

        The threshold goes first: after a ``[table]`` header it would belong to that table.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
        """
        (crate / ".clippy.toml").write_text('msrv = "1.75"\n[[disallowed-methods]]\npath = "std::env::var"\n')
        rust_tasks.complexity(Config.load(root=crate))
        written = (crate / rust_tasks.CLIPPY_CONF_FOLDER / "clippy.toml").read_text()
        assert written.startswith("cognitive-complexity-threshold = 15\n")
        assert written.endswith('msrv = "1.75"\n[[disallowed-methods]]\npath = "std::env::var"\n')
        assert recorder.find("cargo")

    def test_rust_honours_an_explicit_threshold_in_the_crate(
        self, crate: Path, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A crate that sets the key itself keeps it, and the override is reported.

        Args:
            crate: A Rust project root.
            recorder: The command recorder.
            capsys: pytest's output capture.
        """
        (crate / "clippy.toml").write_text("cognitive-complexity-threshold = 30\n")
        rust_tasks.complexity(Config.load(root=crate, complexity_max=10))
        written = (crate / rust_tasks.CLIPPY_CONF_FOLDER / "clippy.toml").read_text()
        assert written == "cognitive-complexity-threshold = 30\n"
        assert "wins over complexity_max (10)" in capsys.readouterr().out
        assert recorder.find("cargo")

    @pytest.mark.parametrize("layer", ["go", "rust"])
    def test_is_outside_all(self, layer: str) -> None:
        """Adding a gate to ``all`` would make it reject input it accepted before.

        Args:
            layer: The language layer.
        """
        spec = lookup("complexity", [layer])
        assert spec is not None
        assert spec.layer == layer
        assert "complexity" not in lookup("all", [layer]).needs


def test_the_three_layers_share_these_names() -> None:
    """A workflow calls these without knowing the language, so dropping one from a layer breaks it."""
    names = [{spec.name for spec in REGISTRY.values() if spec.layer == layer} for layer in ("python", "rust", "go")]
    assert set.intersection(*names) >= {
        "all",
        "complexity",
        "coverage",
        "deps",
        "dist-check",
        "docs-coverage",
        "install",
        "license",
        "sbom",
        "security",
        "test",
        "typecheck",
    }
