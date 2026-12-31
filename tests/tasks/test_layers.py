"""What the Python, Rust and Go layers have in common, and how one is chosen.

The make layer answered "which ``test`` is this?" at sync time, by copying one of python.mk,
rust.mk and go.mk into a repository. A pinned CLI carries all three at once, so the question
moved to runtime and these tests are what pin the answer down: a crate gets cargo, a module gets
go, and a repository with both manifests gets one gate set rather than an ambiguity.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config, detect_layers, rhiza_checks_for
from rhiza_task.spec import REGISTRY, Skip, lookup
from rhiza_task.tasks import (
    extras,
    python,
)
from rhiza_task.tasks import go as go_tasks
from rhiza_task.tasks import rust as rust_tasks

from ..conftest import Recorder
from .conftest import workspace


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

    def test_extra_checks_join_the_derived_or_the_explicit_set(self, crate: Path) -> None:
        """Turning one on keeps the others, and one named twice runs once.

        Args:
            crate: A Rust project root.
        """
        (crate / "rhiza.toml").write_text('extra-rhiza-checks = ["pkg.new", "pytest_rhiza.checks.test_readme"]\n')

        assert Config.load(root=crate).rhiza_checks == (*rhiza_checks_for(("rust",)), "pkg.new")
        explicit = Config.load(root=crate, rhiza_checks=("pkg.own",)).rhiza_checks
        assert explicit == ("pkg.own", "pkg.new", "pytest_rhiza.checks.test_readme")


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
        recorder.outputs = [workspace(("demo",), demo=True)]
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


GO_TASKS = (go_tasks.test, go_tasks.coverage)


RUST_TASKS = (rust_tasks.test, rust_tasks.coverage, rust_tasks.complexity)


PYTHON_TASKS = (
    python.coverage,
    python.test_minimal,
    python.audit,
    python.complexity,
    extras.benchmark,
    extras.hypothesis_test,
    extras.stress,
)


@pytest.mark.parametrize("body", [*GO_TASKS, *RUST_TASKS, *PYTHON_TASKS], ids=lambda f: f"{f.__module__}.{f.__name__}")
def test_a_task_runs_with_and_without_its_report_folder(
    body: Callable[[Config], object], cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first run creates the folder under ``_tests``, and the second finds it there.

    Args:
        body: The task.
        cfg: The resolved config, of a tree with no ``_tests``.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setattr(go_tasks, "_cobertura", lambda *_: None)
    monkeypatch.setattr(go_tasks, "_total_coverage", lambda _: 100.0)
    monkeypatch.setattr(rust_tasks, "_has_doctests", lambda _: False)
    calls = []
    for _ in range(2):
        try:
            body(cfg)
        except Skip as skip:
            assert "radon wrote no report" in str(skip)  # noqa: PT017 - the recorder writes none
        calls.append(len(recorder.calls))
    assert calls[1] == 2 * calls[0] > 0
