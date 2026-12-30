"""The task bodies, and specifically the behaviours the make recipes expressed in shell.

Every test asserts on the argument vector that *would* have been executed, which is what
the make recipes said in ``$$``-escaped shell.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import Failed, Measured, Skip, lookup
from rhiza_task.tasks import book as book_tasks
from rhiza_task.tasks import extras, python, quality
from rhiza_task.tasks import nav as nav_checks
from rhiza_task.tasks.doctor import at_least, parse_version

from ..conftest import Recorder


class TestInstall:
    """python.mk's ``install``."""

    def test_creates_the_venv_and_syncs_frozen(self, cfg: Config, recorder: Recorder) -> None:
        """With a lock file present, the sync is ``--frozen``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "uv.lock").write_text("")
        python.install(cfg)
        sync = next(c for c in recorder.calls if c.tool == "sync")
        assert "--frozen" in sync.flags
        assert "--inexact" in sync.flags

    def test_syncs_unfrozen_without_a_lock_file(self, cfg: Config, recorder: Recorder) -> None:
        """With no lock file, uv is allowed to resolve.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.install(cfg)
        sync = next(c for c in recorder.calls if c.tool == "sync")
        assert "--frozen" not in sync.flags

    def test_stale_lock_file_fails_with_guidance(self, cfg: Config, recorder: Recorder) -> None:
        """An out-of-sync lock file fails, naming the fix.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "uv.lock").write_text("")
        recorder.codes = [0, 1]  # venv ok, `lock --check` reports drift
        with pytest.raises(Failed, match="uv lock"):
            python.install(cfg)

    def test_skips_a_project_without_a_manifest(self, tmp_path: Path, recorder: Recorder) -> None:
        """No ``pyproject.toml`` is a skip, not a failure.

        Args:
            tmp_path: An empty repository.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="pyproject"):
            python.install(Config.load(root=tmp_path))

    def test_reuses_an_existing_virtualenv(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A second run does not recreate the environment, and names the one it reused.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        (cfg.root / ".venv").mkdir()
        python.install(cfg)
        assert "venv" not in recorder.tools()
        assert str(cfg.root / ".venv") in capsys.readouterr().out


class TestTest:
    """python.mk's ``test`` -- the recipe that justified a real language."""

    def test_passes_coverage_flags_when_source_exists(self, cfg: Config, recorder: Recorder) -> None:
        """Coverage is measured against the configured source folder.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test(cfg)
        call = recorder.find("pytest")
        assert "--cov=src" in call.flags
        assert f"--cov-fail-under={cfg.coverage_fail_under}" in call.flags
        assert call.kwargs["withs"] == python.PYTEST_PINS

    def test_passes_the_timeout_where_the_plugin_is_provisioned(self, repo: Path, recorder: Recorder) -> None:
        """``--timeout`` comes from the task, which also injects pytest-timeout (rhiza#1832).

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.test(Config.load(root=repo))
        call = recorder.find("pytest")
        assert "--timeout=60" in call.flags
        assert any(w.startswith("pytest-timeout") for w in call.kwargs["withs"])
        recorder.calls.clear()
        python.test(Config.load(root=repo, test_timeout=0))
        assert "--timeout=0" in recorder.find("pytest").flags

    def test_runs_without_coverage_when_source_is_absent(self, cfg: Config, recorder: Recorder) -> None:
        """A missing source folder degrades to an uncovered run rather than skipping.

        The tests exist and must still run -- only coverage is unavailable. python.mk gets
        this right and it is easy to lose in translation.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        import shutil

        shutil.rmtree(cfg.path("source_folder"))
        python.test(cfg)
        call = recorder.find("pytest")
        assert not [f for f in call.flags if f.startswith("--cov")]
        assert "--html=_tests/html-report/report.html" in call.flags

    def test_retries_once_on_a_teardown_error(self, cfg: Config, recorder: Recorder) -> None:
        """Exit 3 is retried; a passing retry is a pass.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        recorder.codes = [python.PYTEST_INTERNAL_ERROR, 0]
        python.test(cfg)
        assert recorder.tools().count("pytest") == 2

    def test_gives_up_after_two_teardown_errors(self, cfg: Config, recorder: Recorder) -> None:
        """A persistent exit 3 fails rather than looping.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        recorder.codes = [python.PYTEST_INTERNAL_ERROR, python.PYTEST_INTERNAL_ERROR]
        with pytest.raises(Failed, match="internal"):
            python.test(cfg)
        assert recorder.tools().count("pytest") == python.MAX_ATTEMPTS

    @pytest.mark.parametrize("code", [1, 2, 4])
    def test_does_not_retry_a_real_failure(self, cfg: Config, recorder: Recorder, code: int) -> None:
        """Test failures, interruptions and usage errors fail immediately.

        This is the distinction the whole retry rests on: retrying exit 1 would turn a red
        suite into a slow red suite, and could mask a flaky test as a pass.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            code: A non-teardown pytest exit status.
        """
        recorder.codes = [code, 0]
        with pytest.raises(Failed):
            python.test(cfg)
        assert recorder.tools().count("pytest") == 1

    def test_clears_stale_coverage_data_first(self, cfg: Config, recorder: Recorder) -> None:
        """A corrupt ``.coverage`` from a crashed run cannot report a false 0%.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".coverage").write_text("corrupt")
        (cfg.root / ".coverage.host.1").write_text("corrupt")
        python.test(cfg)
        assert not list(cfg.root.glob(".coverage*"))

    def test_keeps_the_coverage_configuration(self, cfg: Config, recorder: Recorder) -> None:
        """``.coveragerc`` is the consumer's file, not stale data (#333).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".coveragerc").write_text("[run]\n")
        python.test(cfg)
        assert (cfg.root / ".coveragerc").is_file()


class TestCoverage:
    """The ``coverage`` gate the Python layer was missing."""

    def test_writes_the_cobertura_path_the_other_layers_write(self, cfg: Config, recorder: Recorder) -> None:
        """One name, one output path, in all three layers.

        python.mk had no ``coverage`` target -- its ``test`` recipe carries the ``--cov``
        flags -- while rust.mk and go.mk both define one, and the gate-parity contract
        lists it for all three.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.coverage(cfg)
        flags = recorder.find("pytest").flags
        assert "--cov-report=xml:_tests/coverage.xml" in flags
        assert f"--cov-fail-under={cfg.coverage_fail_under}" in flags
        assert "--html=_tests/html-report/report.html" not in flags

    def test_shares_its_flags_with_test(self, cfg: Config, recorder: Recorder) -> None:
        """``test`` and ``coverage`` cannot drift, because the flags are built once.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test(cfg)
        from_test = set(recorder.find("pytest").flags)
        assert set(python.coverage_args(cfg)) <= from_test

    def test_skips_without_a_source_folder(self, cfg: Config, recorder: Recorder) -> None:
        """Coverage of nothing is the skip ``--strict`` exists to catch.

        ``test`` warns and runs anyway, because the tests still have to run; ``coverage``
        has nothing left to do at all.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task import runner

        shutil.rmtree(cfg.path("source_folder"))
        state = runner.run(["coverage"], cfg)
        assert state.status_of("coverage") is runner.Status.SKIPPED
        assert "pytest" not in recorder.tools()

    def test_clears_stale_coverage_data_first(self, cfg: Config, recorder: Recorder) -> None:
        """Leftover data from an interrupted run must not be merged into this one.

        Both shapes go: the plain ``.coverage`` file and the per-process
        ``.coverage.<host>.<pid>`` shards that xdist leaves behind.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".coverage").write_text("stale")
        (cfg.root / ".coverage.host.4711").write_text("stale")
        python.coverage(cfg)
        assert not (cfg.root / ".coverage").exists()
        assert not (cfg.root / ".coverage.host.4711").exists()
        assert (cfg.root / "_tests" / "html-coverage").is_dir()

    def test_keeps_the_coverage_configuration(self, cfg: Config, recorder: Recorder) -> None:
        """``.coveragerc`` is the consumer's file, not stale data (#333).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".coveragerc").write_text("[run]\n")
        python.coverage(cfg)
        assert (cfg.root / ".coveragerc").is_file()


class TestTestLowest:
    """The floors gate, and the reason it is a task at all -- see issue #169."""

    def test_resolves_lowest_direct_in_an_ephemeral_environment(self, cfg: Config, recorder: Recorder) -> None:
        """The resolver mode is the gate; ``--isolated`` is what keeps it side-effect free.

        Without ``--isolated`` uv re-resolves the project environment in place and leaves
        ``.venv`` and ``uv.lock`` downgraded, so a gate would rewrite a tracked file and
        change what every later task runs against.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test_lowest(cfg)
        uv_args = recorder.find("pytest").kwargs["uv_args"]
        assert list(python.LOWEST_DIRECT) == ["--isolated", "--resolution", "lowest-direct"]
        assert set(python.LOWEST_DIRECT) <= set(uv_args)

    def test_asks_about_the_pieces_install_syncs(self, cfg: Config, recorder: Recorder) -> None:
        """The environment the floors are resolved for is the one ``install`` builds.

        rhiza's workflow restated ``--all-extras --all-groups`` by hand beside a task that
        already had the setting, which is the drift this reuse removes.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg = replace(cfg, uv_sync_args=("--group", "test"))
        python.test_lowest(cfg)
        assert list(recorder.find("pytest").kwargs["uv_args"])[-2:] == ["--group", "test"]

    def test_selects_the_suite_the_way_test_does(self, cfg: Config, recorder: Recorder) -> None:
        """One argument builder, so the two gates cannot disagree about what the suite is.

        Asserted as a subset of what ``test`` passes rather than against the builder itself:
        that says both things at once -- every selection flag is shared, and this gate adds
        none of its own.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test(cfg)
        from_test = set(recorder.find("pytest").flags)
        recorder.calls.clear()
        python.test_lowest(cfg)
        flags = recorder.find("pytest").flags
        assert set(flags) <= from_test
        assert "auto" in flags

    def test_measures_no_coverage(self, cfg: Config, recorder: Recorder) -> None:
        """The subject is whether the suite runs at the floors, not what it covers.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test_lowest(cfg)
        assert not [f for f in recorder.find("pytest").flags if f.startswith("--cov")]

    def test_the_pins_and_the_floors_name_the_same_packages(self) -> None:
        """``test`` runs exact versions and ``test-lowest`` the oldest of the same six (#467)."""
        pins = dict(pin.split("==") for pin in python.PYTEST_PINS)
        assert all(re.fullmatch(r"\d+\.\d+\.\d+", version) for version in pins.values())
        assert list(pins) == [floor.split(">=")[0] for floor in python.PYTEST_WITHS]
        assert (f"pytest=={pins['pytest']}",) == python.MINIMAL_WITHS

    def test_test_lowest_injects_the_floors(self, cfg: Config, recorder: Recorder) -> None:
        """An exact pin would leave ``lowest-direct`` nothing to lower.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test_lowest(cfg)
        assert recorder.find("pytest").kwargs["withs"] == python.PYTEST_WITHS

    def test_dependabot_watches_the_pins(self) -> None:
        """The requirements file exists for dependabot, so a moved file must move there too."""
        root = Path(__file__).resolve().parents[2]
        config = (root / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        folder = python.TEST_TOOLS_FILE.resolve().parent.relative_to(root).as_posix()
        assert f"package-ecosystem: pip\n    directory: /{folder}\n" in config

    def test_every_injected_package_carries_a_floor(self) -> None:
        """A bare name in :data:`PYTEST_WITHS` resolves to the oldest release on PyPI.

        The injected packages are direct requirements too, so ``lowest-direct`` applies to
        them: an unpinned ``pytest`` here resolves to 2.0.0, whose sdist does not build, and
        the gate fails on its own instrumentation without reaching a single floor. Asserted
        as the *shape* of every entry rather than as the six versions -- moving a floor is a
        decision, while a seventh package arriving without one is the mistake this catches.
        """
        assert all(">=" in w or "==" in w for w in python.PYTEST_WITHS)

    def test_pytest_floor_reads_the_template_pytest_ini(self) -> None:
        """The injected pytest is new enough for the strict ini keys rhiza ships.

        rhiza's ``pytest.ini`` sets ``strict_markers`` / ``strict_config`` under
        ``--strict-config``; pytest 8 rejects those keys as unknown, and 9.0.0-9.0.2 ignore
        the ``addopts`` spelling of the same rules. A floor below 9.1 makes ``test-lowest``
        fail on the template's own configuration in every consumer that still allows 8.
        """
        (pytest_floor,) = [w for w in python.PYTEST_WITHS if w.startswith("pytest>=")]
        assert tuple(int(p) for p in pytest_floor.removeprefix("pytest>=").split(".")[:2]) >= (9, 1)

    def test_skips_a_repository_with_no_tests(self, cfg: Config, recorder: Recorder) -> None:
        """No test files is the same skip ``test`` reports, not a floors failure.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task import runner

        shutil.rmtree(cfg.path("tests_folder"))
        state = runner.run(["test-lowest"], cfg)
        assert state.status_of("test-lowest") is runner.Status.SKIPPED
        assert "pytest" not in recorder.tools()

    def test_arrives_through_install_so_the_setup_hook_runs(self, cfg: Config, recorder: Recorder) -> None:
        """#169 itself: the gate that bypassed the graph bypassed ``local-setup.sh`` with it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task import runner

        state = runner.run(["test-lowest"], cfg)
        assert state.status_of("setup") is runner.Status.OK
        assert state.status_of("install") is runner.Status.OK


class TestTestMinimal:
    """The core-dependencies import gate -- rhiza#1904."""

    @pytest.fixture
    def with_import_test(self, cfg: Config) -> Config:
        """Add the import test rhiza's ``python-core`` ships.

        Args:
            cfg: The resolved config.

        Returns:
            The same config, its tests folder now holding the import test.
        """
        (cfg.path("tests_folder") / python.IMPORT_TEST).write_text("def test_imports():\n    assert True\n")
        return cfg

    def test_drops_the_default_groups_in_an_ephemeral_environment(
        self, with_import_test: Config, recorder: Recorder
    ) -> None:
        """No dependency group, no extra, and the synced ``.venv`` left as it was.

        Args:
            with_import_test: The resolved config.
            recorder: The uv recorder.
        """
        python.test_minimal(with_import_test)
        uv_args = list(recorder.find("pytest").kwargs["uv_args"])
        assert uv_args == ["--isolated", "--no-default-groups"]

    def test_does_not_reuse_the_install_selection(self, with_import_test: Config, recorder: Recorder) -> None:
        """``uv_sync_args`` names the optional pieces, which are what this gate leaves out.

        Args:
            with_import_test: The resolved config.
            recorder: The uv recorder.
        """
        cfg = replace(with_import_test, uv_sync_args=("--all-extras", "--all-groups"))
        python.test_minimal(cfg)
        call = recorder.find("pytest")
        assert not {"--all-extras", "--all-groups"} & {*call.kwargs["uv_args"], *call.flags}

    def test_runs_only_the_import_test_with_only_pytest(self, with_import_test: Config, recorder: Recorder) -> None:
        """The suite may import test-only packages; the gate must not run it.

        Args:
            with_import_test: The resolved config.
            recorder: The uv recorder.
        """
        python.test_minimal(with_import_test)
        call = recorder.find("pytest")
        assert call.flags[0] == f"tests/{python.IMPORT_TEST}"
        assert not [f for f in call.flags if f.startswith(("--cov", "-n"))]
        assert call.kwargs["withs"] == python.MINIMAL_WITHS

    def test_skips_without_the_import_test(self, cfg: Config, recorder: Recorder) -> None:
        """A repository that excluded the file has nothing for this gate to run.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task import runner

        state = runner.run(["test-minimal"], cfg)
        assert state.status_of("test-minimal") is runner.Status.SKIPPED
        assert "pytest" not in recorder.tools()

    def test_arrives_through_setup_not_install(self, with_import_test: Config, recorder: Recorder) -> None:
        """A native build dependency still gets provisioned; the full sync is skipped.

        Args:
            with_import_test: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task import runner

        state = runner.run(["test-minimal"], with_import_test)
        assert state.status_of("setup") is runner.Status.OK
        assert state.status_of("install") is None


class TestTypecheck:
    """python.mk's ``typecheck``, including the ty/mypy asymmetry."""

    def test_ty_only_by_default(self, cfg: Config, recorder: Recorder) -> None:
        """One checker, no ``--strict``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.typecheck(cfg)
        assert recorder.tools() == ["ty"]
        assert recorder.find("ty").flags == ["check", "--error-on-warning", "src"]

    def test_ty_warnings_fail_whatever_version_runs(self, repo: Path, recorder: Recorder) -> None:
        """``--error-on-warning`` survives a moved pin, so a warning-only run never passes.

        ty 0.0.78 already exits 1 on a warning; the flag is what keeps that true for a
        consumer whose ``ty_version`` names a release with another default.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.typecheck(Config.load(root=repo, ty_version=">=0.0.18"))
        assert "--error-on-warning" in recorder.find("ty").flags

    def test_provisions_ty_at_the_pinned_version(self, cfg: Config, recorder: Recorder) -> None:
        """``--with ty`` bare made the verdict a fact about the day the job ran -- see #170.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.typecheck(cfg)
        assert recorder.find("ty").kwargs["withs"] == (f"ty{cfg.ty_version}",)
        assert cfg.ty_version.startswith("==")

    def test_a_consumer_can_move_or_drop_the_pin(self, repo: Path, recorder: Recorder) -> None:
        """Both versions are settings, so the answer this package ships is not the only one.

        An empty value is the bare name again -- whatever is newest -- which is why it is
        spellable in the manifest at all.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.typecheck(Config.load(root=repo, typechecker="both", ty_version=">=0.0.18", mypy_version="==1.18.2"))
        assert recorder.find("ty").kwargs["withs"] == ("ty>=0.0.18",)
        assert recorder.find("mypy").kwargs["withs"] == ("mypy==1.18.2",)
        recorder.calls.clear()
        python.typecheck(Config.load(root=repo, ty_version=""))
        assert recorder.find("ty").kwargs["withs"] == ("ty",)

    def test_both_runs_ty_then_mypy_strict(self, repo: Path, recorder: Recorder) -> None:
        """``both`` runs them in order, and only mypy gets ``--strict``.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        cfg = Config.load(root=repo, typechecker="both")
        python.typecheck(cfg)
        assert recorder.tools() == ["ty", "mypy"]
        assert recorder.find("mypy").flags == ["--strict", "src"]
        # The default: mypy is pinned like ty, since mypy 2.5.0 turned unchanged consumers
        # red overnight (#281).
        assert recorder.find("mypy").kwargs["withs"] == ("mypy==2.5.0",)
        assert cfg.mypy_version == "==2.5.0"


class TestDerivedAccumulators:
    """The ``+=`` accumulators, replaced by derivation from the registry."""

    def test_deps_adds_the_marimo_folder_and_dep004(self, cfg: Config, recorder: Recorder) -> None:
        """marimo.mk's two ``+=`` lines, derived instead of accumulated.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg.path("marimo_folder").mkdir(parents=True)
        python.deps(cfg)
        flags = recorder.find("deptry").flags
        assert cfg.marimo_folder in [*recorder.find("deptry").args]
        assert "DEP004" in flags

    def test_deps_runs_deptry_in_the_project_environment(self, cfg: Config, recorder: Recorder) -> None:
        """The deps task runs deptry via ``uv run --with deptry``, never an isolated ``uvx`` (#222).

        deptry maps a distribution to its import name from *installed* metadata. Under
        ``uvx`` the project's packages are absent, so ``pyyaml``/``yaml`` is reported as both
        missing and unused unless the consumer hand-maintains a module-name map.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.deps(cfg)
        call = recorder.find("deptry")
        assert call.kind == "uv_run"
        assert call.kwargs["withs"] == (f"deptry{cfg.deptry_version}",)
        assert not call.kwargs.get("no_project")
        assert call.flags == [cfg.source_folder]
        assert not [c for c in recorder.calls if c.kind == "uvx" and c.tool == "deptry"]

    def test_deps_omits_dep004_without_notebooks(self, cfg: Config, recorder: Recorder) -> None:
        """No notebook folder, no notebook-specific ignore.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.deps(cfg)
        assert "DEP004" not in recorder.find("deptry").flags

    def test_deps_skips_when_nothing_to_scan(self, tmp_path: Path, recorder: Recorder) -> None:
        """With no source and no notebooks there is nothing to check.

        Args:
            tmp_path: An empty repository.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="deptry"):
            python.deps(Config.load(root=tmp_path))

    def test_license_exempts_docutils_and_keeps_partial_match(self, cfg: Config, recorder: Recorder) -> None:
        """``--partial-match`` is present, and marimo's docutils exemption is derived.

        Without ``--partial-match`` the gate compares against the whole licence string and
        ``GPL`` never equals "GNU General Public License v2 or later (GPLv2+)", which is how
        it passed with a GPL package installed.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.license_(cfg)
        flags = recorder.find("pip-licenses").flags
        assert "--partial-match" in flags
        assert "--fail-on=GPL;LGPL;AGPL" in flags
        assert "docutils" in flags

    def test_license_omits_the_ignore_flag_when_nothing_is_exempt(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--ignore-packages`` errors on a bare flag, so it is omitted entirely.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        from rhiza_task.spec import REGISTRY

        monkeypatch.delitem(REGISTRY, "marimo")
        python.license_(cfg)
        assert "--ignore-packages" not in recorder.find("pip-licenses").flags


class TestQuality:
    """quality.mk's gates."""

    def test_fmt_names_the_config_explicitly(self, cfg: Config, recorder: Recorder) -> None:
        """Without ``--config``, prek treats nested configs as separate projects.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".pre-commit-config.yaml").write_text("repos: []\n")
        quality.fmt(cfg)
        assert recorder.find("prek").flags == ["run", "--all-files", "--config", ".pre-commit-config.yaml"]

    def test_rhiza_test_runs_the_pinned_plugin(self, cfg: Config, recorder: Recorder) -> None:
        """The checks arrive installed and enumerated, never globbed.

        Globbing would collect pytest-rhiza's Rust and Go modules, which cannot pass here.
        This is jointview's 60-line Makefile override, as a default.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.rhiza_test(cfg)
        call = recorder.find("pytest")
        assert "--pyargs" in call.flags
        assert "pytest_rhiza.checks.test_readme" in call.flags
        assert not [f for f in call.flags if "test_cargo_toml" in f or "test_go_module" in f]
        assert call.kwargs["withs"] == (cfg.pytest_rhiza,)

    def test_rhiza_test_omits_the_with_when_the_provider_is_empty(self, cfg: Config, recorder: Recorder) -> None:
        """An empty ``pytest_rhiza`` drops ``--with`` rather than passing an empty spec.

        The pin is right for a consumer and wrong for anyone testing an unreleased check
        against a real subject: ``--with`` overrides whatever the project environment
        resolved, so there was no way to run the working tree's own copy. Empty says so, and
        ``uv run`` then answers from the project environment. Passing ``("",)`` through would
        be the other reading, and it is the broken one -- ``uv run --with ''``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.rhiza_test(replace(cfg, pytest_rhiza=""))
        assert recorder.find("pytest").kwargs["withs"] == ()

    def test_rhiza_test_reads_whitespace_as_empty(self, cfg: Config, recorder: Recorder) -> None:
        """``pytest-rhiza = " "`` means the same thing as ``""``.

        A TOML value cannot be stripped on the way in -- :func:`_coerce` only sees the
        environment layer -- so the setting arrives as written, and a spec of pure whitespace
        is not a spec.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.rhiza_test(replace(cfg, pytest_rhiza="  "))
        assert recorder.find("pytest").kwargs["withs"] == ()

    def test_rhiza_test_tells_the_docstring_check_where_to_look(self, cfg: Config, recorder: Recorder) -> None:
        """``RHIZA_DOCTEST_FOLDERS`` carries ``source_folder`` into the checks.

        Without it ``test_docstrings`` falls back to a literal ``src`` and reports
        ``SKIPPED  No doctest folder found`` -- a green gate that measured nothing, which is
        exactly the regression rhiza's doctest gate exists to prevent.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.rhiza_test(cfg)
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": cfg.source_folder}

    def test_rhiza_test_honours_a_relocated_source_folder(self, cfg: Config, recorder: Recorder) -> None:
        """A repo declaring ``source-folder = "utils"`` gets its doctests checked.

        The default would pass the assertion above by coincidence, since ``source_folder``
        already defaults to ``src``. This is the case that actually failed: rhiza itself
        ships configuration, so its only non-test Python is ``utils/``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        relocated = replace(cfg, source_folder="utils")
        quality.rhiza_test(relocated)
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": "utils"}

    def test_rhiza_test_never_deselects_a_check(self, cfg: Config, recorder: Recorder) -> None:
        """No ``-k``: pytest-rhiza's version checks tolerate a release in flight themselves.

        The deselection this replaces named a check removed before pytest-rhiza v0.4.0, so it
        excluded nothing while announcing that it had (#256).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.rhiza_test(cfg)
        assert "-k" not in recorder.find("pytest").flags

    def test_fmt_skips_without_a_config(self, cfg: Config, recorder: Recorder) -> None:
        """No ``.pre-commit-config.yaml`` is a skip with a reason, not a failure.

        This is the outcome that lets one aggregate serve repositories with different
        bundles installed -- and the one ``--strict`` promotes when a consumer wants a
        missing config to be a red build.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match=r"\.pre-commit-config\.yaml"):
            quality.fmt(cfg)
        assert recorder.calls == []

    def test_todos_reports_file_and_line(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """A TODO is reported with a repo-relative path and a line number.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        (cfg.root / "src" / "thing.py").write_text("x = 1\n# TODO: fix me\n")
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "src/thing.py:2" in out
        assert "1 item(s) found" in out

    def test_todos_ignores_the_virtualenv(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """A dependency's TODO comments are not this project's business.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        venv = cfg.root / ".venv" / "lib"
        venv.mkdir(parents=True)
        (venv / "vendored.py").write_text("# FIXME: not ours\n")
        quality.todos(cfg)
        assert "0 item(s) found" in capsys.readouterr().out

    def test_todos_skips_an_unreadable_file_without_losing_the_rest(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One unopenable path costs its own hits, not every hit after it.

        Patched rather than provoked with a permission bit: ``chmod`` does not deny the
        owner a read on Windows, and Windows is in the matrix deliberately.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        (cfg.root / "src" / "locked.py").write_text("# TODO: never seen\n")
        (cfg.root / "src" / "open.py").write_text("# TODO: still reported\n")
        real = Path.read_text

        def read_text(self: Path, *args: object, **kwargs: object) -> str:
            """Raise for the locked file, and read everything else normally.

            Args:
                self: The path being read.
                *args: Passed through.
                **kwargs: Passed through.

            Returns:
                The file's text.

            Raises:
                PermissionError: When the path is the locked file.
            """
            if self.name == "locked.py":
                raise PermissionError(self.name)
            return real(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", read_text)
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "src/open.py:1" in out
        assert "locked.py" not in out
        assert "1 item(s) found" in out

    def test_todos_skips_an_unreadable_folder_without_losing_the_rest(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A folder nobody may list costs its own hits only (#387).

        Patched for the reason the test above gives.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        for folder in ("locked", "open"):
            (cfg.root / folder).mkdir()
            (cfg.root / folder / "a.py").write_text("# TODO: here\n")
        real = Path.iterdir

        def iterdir(self: Path) -> Iterator[Path]:
            """Refuse the locked folder, and list everything else normally.

            Args:
                self: The folder being listed.

            Returns:
                Its entries.

            Raises:
                PermissionError: When it is the locked folder.
            """
            if self.name == "locked":
                raise PermissionError(self.name)
            return real(self)

        monkeypatch.setattr(Path, "iterdir", iterdir)
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "open/a.py:1" in out
        assert "1 item(s) found" in out


class TestHypothesis:
    """test.mk's ``hypothesis-test``."""

    def test_no_tests_collected_is_a_skip(self, cfg: Config, recorder: Recorder) -> None:
        """A project with no property tests is a valid project, but nothing was measured (#344).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        recorder.codes = [extras.PYTEST_NO_TESTS_COLLECTED]
        with pytest.raises(Skip, match="no hypothesis/property tests collected"):
            extras.hypothesis_test(cfg)

    def test_a_failing_property_fails_the_gate(self, cfg: Config, recorder: Recorder) -> None:
        """Exit 1 is a real failure.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        recorder.codes = [1]
        with pytest.raises(Failed):
            extras.hypothesis_test(cfg)


@pytest.mark.parametrize(("gate", "folder"), [("benchmark", "benchmarks"), ("stress", "stress")])
class TestNothingCollected:
    """``benchmark`` and ``stress``: a folder with nothing to run in it."""

    def test_is_a_skip_that_does_not_block_the_book(
        self, cfg: Config, recorder: Recorder, gate: str, folder: str
    ) -> None:
        """An ``__init__.py`` alone satisfied the guard, and pytest's 5 then failed the gate (#401).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            gate: The task.
            folder: Its folder below the tests.
        """
        (cfg.path("tests_folder") / folder).mkdir()
        (cfg.path("tests_folder") / folder / "__init__.py").touch()
        body = getattr(extras, gate)
        recorder.codes = [extras.PYTEST_NO_TESTS_COLLECTED]
        with pytest.raises(Skip, match="collected"):
            body(cfg)

    def test_any_other_status_is_a_failure(self, cfg: Config, recorder: Recorder, gate: str, folder: str) -> None:
        """A failing test keeps its own status.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            gate: The task.
            folder: Its folder below the tests.
        """
        recorder.codes = [1]
        with pytest.raises(Failed, match=f"{folder} (tests )?failed") as excinfo:
            getattr(extras, gate)(cfg)
        assert excinfo.value.code == 1


class TestBook:
    """book.mk's ``book``."""

    @pytest.fixture(autouse=True)
    def zensical(self, recorder: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
        """Have the recorded build write a page to ``_book``, as ``site_dir: _book`` makes it.

        Args:
            recorder: The uv recorder, which must be patched in first.
            monkeypatch: pytest's patcher.
        """
        recorded = recorder.make("uvx")

        def fake_uvx(tool: str, *args: str, **kwargs: object) -> int:
            """Record the call, and write the site when it is the build.

            Args:
                tool: The tool name.
                *args: Its arguments.
                **kwargs: The keyword arguments, notably ``cwd``.

            Returns:
                The recorder's canned exit status.
            """
            if tool.startswith("zensical"):
                site = Path(str(kwargs["cwd"])) / "_book"
                site.mkdir(exist_ok=True)
                (site / "index.html").write_text("<p>built</p>")
            return recorded(tool, *args, **kwargs)

        monkeypatch.setattr(book_tasks, "uvx", fake_uvx)

    @pytest.mark.parametrize("leftover", [False, True], ids=["fresh", "over-an-earlier-build"])
    def test_fails_when_the_site_went_to_another_folder(self, cfg: Config, leftover: bool) -> None:
        """``site_dir`` and ``book_output`` disagree: no book was built where it was promised (#360).

        Args:
            cfg: The resolved config.
            leftover: Whether an earlier book is still in ``book_output``.
        """
        (cfg.root / "mkdocs.yml").write_text("site_dir: _book\n")
        if leftover:
            (cfg.root / "public").mkdir()
            (cfg.root / "public" / "index.html").write_text("<p>old</p>")
        with pytest.raises(Failed, match=r"wrote nothing to 'public' -- set `site_dir: public` in mkdocs\.yml"):
            book_tasks.book(replace(cfg, book_output="public"))
        assert not (cfg.root / "public").exists()

    def test_fails_when_the_build_leaves_an_empty_folder(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """An empty folder is no more a book than a missing one.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        (cfg.root / "mkdocs.yml").write_text("site_dir: _book\n")
        monkeypatch.setattr(book_tasks, "uvx", lambda *a, **k: cfg.path("book_output").mkdir())
        with pytest.raises(Failed, match="wrote nothing to '_book'"):
            book_tasks.book(cfg)

    def test_names_the_paper_as_a_prerequisite(self) -> None:
        """The book publishes the paper's PDF, so building the book must compile it.

        Asserted on the registry rather than on a vector, because there is no vector: the
        PDF needs no copy step. tectonic writes it beside its source and ``paper_folder`` is
        inside ``docs_dir``, so the only two moving parts are this prerequisite and the
        ``nav`` entry in ``mkdocs.yml`` -- and this is the half a test can hold.
        """
        spec = lookup("book")
        assert spec is not None
        assert "paper" in spec.needs

    def test_prunes_latex_artifacts_but_keeps_the_pdf(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The published site carries the paper's PDF and source, not the build's scratch files.

        ``paper.log`` is the one that matters: it records absolute paths from the machine
        that built it, and publishing it to Pages is a leak of build environment rather than
        a cosmetic wart. zensical cannot exclude it, so the prune happens after the build.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        published = cfg.path("book_output") / "paper"

        # The fake site has to be written by the stand-in for zensical, not before the call:
        # `book` rmtree's the output first, so anything staged earlier is gone by then.
        def fake_uvx(tool: str, *args: str, **kwargs: object) -> int:
            """Write the paper folder the real build would have copied out of docs_dir.

            Args:
                tool: The tool name, unused.
                *args: Its arguments, unused.
                **kwargs: Ignored.

            Returns:
                0, as a successful build does.
            """
            published.mkdir(parents=True, exist_ok=True)
            for name in ("paper.pdf", "paper.tex", "paper.aux", "paper.log", "paper.out", "paper.synctex.gz"):
                (published / name).write_text("x")
            return 0

        monkeypatch.setattr(book_tasks, "uvx", fake_uvx)
        book_tasks.book(cfg)

        assert sorted(p.name for p in published.iterdir()) == ["paper.pdf", "paper.tex"]

    def test_leaves_a_paper_folder_outside_the_docs_tree_alone(self, cfg: Config, recorder: Recorder) -> None:
        """A paper outside ``docs/`` was never copied into the site, so there is nothing to prune.

        The guard matters because the prune is scoped by a relative path: without the check,
        ``relative_to`` would raise on a ``paper_folder`` the build never published.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        outside = replace(cfg, paper_folder="writing/paper")
        (cfg.root / "writing" / "paper").mkdir(parents=True)

        book_tasks.book(outside)

        assert (cfg.path("book_output") / ".nojekyll").is_file()

    def test_tolerates_a_site_with_no_published_paper_folder(self, cfg: Config, recorder: Recorder) -> None:
        """``paper`` skipped, so the build copied no paper folder and the prune is a no-op.

        The common case in a repository with no ``.tex`` at all, and the one that must not
        raise on a missing directory.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        book_tasks.book(cfg)
        assert not (cfg.path("book_output") / "paper").exists()

    def test_masks_build_paths_in_the_published_reports(self, cfg: Config, recorder: Recorder) -> None:
        """The published copy carries no absolute paths; ``_tests/`` keeps them.

        A report is written for the machine that produced it and then published to the web.
        pytest records the repository root as its ``rootdir``, and pytest-xdist stamps every
        test with a worker banner naming the interpreter -- which under ``uv run --with``
        sits in the user's home. Both are masked in the copy, and deliberately left alone in
        ``_tests/``, which is what a developer reads locally.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        reports = cfg.root / "_tests"
        reports.mkdir()
        banner = f"[gw0] linux -- Python 3.11.15 {Path.home()}/.cache/uv/bin/python"
        original = f"rootdir: {cfg.root}\n{banner}\n"
        (reports / "report.html").write_text(original)
        (reports / "coverage.xml").write_text(f"<source>{cfg.root}/src</source>")

        book_tasks.book(cfg)

        published = cfg.root / "docs" / "reports"
        scrubbed = (published / "report.html").read_text()
        assert str(cfg.root) not in scrubbed
        assert str(Path.home()) not in scrubbed
        assert "rootdir: ." in scrubbed
        assert "~/.cache/uv/bin/python" in scrubbed
        assert (published / "coverage.xml").read_text() == "<source>./src</source>"

        # The source of truth for a local reader is untouched.
        assert (reports / "report.html").read_text() == original

    def test_a_home_of_slash_masks_nothing(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A container run under an arbitrary user id has ``HOME=/``, and every link broke (#405).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(book_tasks.Path, "home", lambda: Path(cfg.root.anchor))
        page = cfg.root / "report.html"
        page.write_text(f'<link href="css/x.css"></link> {cfg.root}')
        book_tasks._scrub_local_paths(cfg.root, cfg.root)
        assert page.read_text() == '<link href="css/x.css"></link> .'

    def test_leaves_binary_and_unreadable_report_files_alone(self, cfg: Config, recorder: Recorder) -> None:
        """A report file that is not decodable UTF-8 is skipped, not fatal.

        The report tree carries PNGs and icons beside its HTML. Those are excluded by suffix
        already, but a ``.json`` or ``.html`` that turns out to be undecodable must not cost
        the book its build -- publishing is not the place to fail on somebody else's artefact.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        reports = cfg.root / "_tests"
        reports.mkdir()
        (reports / "broken.json").write_bytes(b"\xff\xfe not utf-8 \x00")
        (reports / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        book_tasks.book(cfg)

        published = cfg.root / "docs" / "reports"
        assert (published / "broken.json").read_bytes() == b"\xff\xfe not utf-8 \x00"
        assert (published / "logo.png").is_file()

    def test_rewrites_only_the_files_that_carry_a_path(self, cfg: Config, recorder: Recorder) -> None:
        """A report with nothing to mask is left byte-identical rather than rewritten.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        reports = cfg.root / "_tests"
        reports.mkdir()
        (reports / "clean.html").write_text("<p>nothing absolute here</p>")

        book_tasks.book(cfg)

        assert (cfg.root / "docs" / "reports" / "clean.html").read_text() == "<p>nothing absolute here</p>"

    def test_skips_without_a_mkdocs_config(self, cfg: Config, recorder: Recorder) -> None:
        """No ``mkdocs.yml``, nothing to build.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="mkdocs"):
            book_tasks.book(cfg)

    def test_builds_and_writes_nojekyll(self, cfg: Config, recorder: Recorder) -> None:
        """The output directory gets a ``.nojekyll`` marker for GitHub Pages.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        book_tasks.book(cfg)
        assert (cfg.path("book_output") / ".nojekyll").is_file()
        assert recorder.find(f"zensical{cfg.zensical_version}").flags[0] == "build"

    def test_mkdocstrings_is_provisioned_by_default(self, cfg: Config, recorder: Recorder) -> None:
        """The zensical run must carry mkdocstrings without the repo configuring anything.

        rhiza's ``book`` bundle enables the plugin in ``docs/mkdocs-base.yml`` for every
        consumer, and no bundle can install it -- so an empty default made zensical fail with
        "mkdocstrings plugin is enabled, but mkdocstrings is not installed" on a freshly
        synced repo. Asserted on ``withs`` rather than on the config value, because passing
        the setting to :func:`uvx` is the half that actually reaches the build.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        book_tasks.book(cfg)
        withs = recorder.find(f"zensical{cfg.zensical_version}").kwargs["withs"]
        assert any("mkdocstrings" in spec for spec in withs), (
            f"the book build must provision mkdocstrings; withs={withs!r}"
        )

    def test_extra_packages_can_be_turned_off_in_the_manifest(self, cfg: Config, recorder: Recorder) -> None:
        """``mkdocs-extra-packages = []`` must reach the build as no packages at all.

        The escape hatch for the non-empty default. TOML is the only layer that can express
        it -- ``.rhiza/.env`` and the environment drop empties on purpose -- so if this
        stopped working the default would be impossible to opt out of.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        (cfg.root / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.0.0"\n\n[tool.rhiza-task]\nmkdocs-extra-packages = []\n'
        )
        reloaded = Config.load(root=cfg.root)
        assert reloaded.mkdocs_extra_packages == ()
        book_tasks.book(reloaded)
        assert not recorder.find(f"zensical{reloaded.zensical_version}").kwargs["withs"]

    def test_generates_a_coverage_badge_when_coverage_exists(self, cfg: Config, recorder: Recorder) -> None:
        """The badge is produced from the XML report that ``test`` leaves behind.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        (cfg.root / "_tests").mkdir()
        (cfg.root / "_tests" / "coverage.xml").write_text("<coverage/>")
        book_tasks.book(cfg)
        assert "genbadge[coverage]==1.1.3" in recorder.tools()


class TestBookNav:
    """``book-nav``: the gate on what the built site actually contains."""

    NAV = """\
site_name: demo
nav:
  - Home: index.md
  # a comment inside the block
  - Guides:
      - Deep: guides/deep.md
  - Paper: paper/paper.pdf
  - bare.md
  - Upstream: https://example.com/x.pdf

extra:
  social: []
"""

    def test_parses_titles_sections_bare_paths_and_skips_urls(self) -> None:
        """The parser collects file targets and ignores what names no file.

        Four shapes in one fixture, because they are the whole grammar mkdocs documents and
        the parser is hand-written: a titled page, a section header with no value, an asset,
        a bare path, and an external URL. The URL is the one that must *not* appear -- a
        docs gate that reaches the network fails on somebody else's outage.
        """
        assert nav_checks._nav_targets(self.NAV) == [
            "index.md",
            "guides/deep.md",
            "paper/paper.pdf",
            "bare.md",
        ]

    @pytest.mark.parametrize(
        ("item", "expected"),
        [
            ('- Home: "index.md"', "index.md"),
            ("- Home: 'index.md'", "index.md"),
            ('- "index.md"', "index.md"),
            ('- "FAQ: short": faq.md', "faq.md"),
            ("- 'It''s here': faq.md", "faq.md"),
            ("- FAQ: faq.md # note", "faq.md"),
            ("- faq.md  # note", "faq.md"),
            ("- C#: csharp.md", "csharp.md"),
            ("- FAQ & Troubleshooting: my page.md", "my page.md"),
            ("- Guides: # a section", None),
            ('- "Guides":', None),
            ('- Upstream: "https://example.com/x.pdf"', None),
            ("- https://example.com/ # note", None),
        ],
    )
    def test_reads_quotes_and_comments_as_yaml_does(self, item: str, expected: str | None) -> None:
        """Quotes and comments are YAML's, not part of the path (#335).

        Kept in the target, they reported pages that were built as missing.

        Args:
            item: One line of the nav block, stripped.
            expected: The target it names, or None when it names no file.
        """
        assert nav_checks._nav_target(item) == expected

    def test_reads_a_list_at_the_key_s_own_indentation(self) -> None:
        """Valid YAML, and it used to end the block at its first item (#335).

        The gate then skipped with "no nav targets", so a missing page went unreported. The
        next top-level key still ends the block.
        """
        text = "nav:\n- Home: index.md\n- Guides:\n  - Deep: guides/deep.md\nplugins:\n- search\n"
        assert nav_checks._nav_targets(text) == ["index.md", "guides/deep.md"]

    def test_returns_nothing_without_a_nav_block(self) -> None:
        """A config with no ``nav:`` declares no targets, which is not an error."""
        assert nav_checks._nav_targets("site_name: demo\nextra: {}\n") == []

    def test_ignores_a_nav_written_as_a_mapping(self) -> None:
        """An entry with no ``- `` yields no target, rather than a mis-sliced one.

        Writing ``nav:`` as a mapping instead of a list is a real mkdocs mistake, and the
        branch that skips it is load-bearing rather than defensive: without it the line falls
        through to ``stripped[2:]``, which would strip two characters off the *title* and
        report ``index.md`` as a target it never actually found. Failing to parse is fine
        here; inventing a target is not, because this gate's whole output is a list of names.
        """
        assert nav_checks._nav_targets("nav:\n  Home: index.md\n") == []

    @pytest.mark.parametrize(
        "link", ["https://a.b/c", "mailto:a@b.c", "'mailto:a@b.c'", "tel:123", "/api/", "//cdn.example/x"]
    )
    def test_a_link_is_not_a_target(self, link: str) -> None:
        """Only what the build writes can be missing from it (#406).

        Args:
            link: The entry's value.
        """
        assert nav_checks._nav_targets(f"nav:\n  - Link: {link}\n  - Home: index.md\n") == ["index.md"]

    def test_markdown_resolves_to_either_built_form(self) -> None:
        """A page may be published as ``x.html`` or ``x/index.html``; an asset only as itself.

        Which of the two applies is mkdocs's ``use_directory_urls``, and this gate has no
        opinion on it -- accepting either answers "was the page built", which is the question.
        """
        assert nav_checks._built_candidates("faq.md") == ("faq.html", "faq/index.html")
        assert nav_checks._built_candidates("paper/paper.pdf") == ("paper/paper.pdf",)

    @pytest.mark.parametrize(("page", "built"), [("README.md", "index.html"), ("guide/README.md", "guide/index.html")])
    def test_a_readme_is_its_folder_s_index_page(self, cfg: Config, page: str, built: str) -> None:
        """Mkdocs and zensical both publish it that way, and it was reported missing (#385).

        Args:
            cfg: The resolved config.
            page: The nav entry.
            built: Where the build puts it.
        """
        (cfg.root / "mkdocs.yml").write_text(f"nav:\n  - Guide: {page}\n")
        target = cfg.path("book_output") / built
        target.parent.mkdir(parents=True)
        with pytest.raises(Failed, match="1 of 1"):
            book_tasks.book_nav(cfg)
        target.write_text("x")
        book_tasks.book_nav(cfg)

    def test_passes_when_every_target_was_built(self, cfg: Config) -> None:
        """All four targets present, in both markdown forms, so the gate is silent.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "mkdocs.yml").write_text(self.NAV)
        output = cfg.path("book_output")
        for built in ("index.html", "guides/deep/index.html", "paper/paper.pdf", "bare.html"):
            target = output / built
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x")

        book_tasks.book_nav(cfg)

    def test_fails_naming_the_missing_asset(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """The published 404 this gate exists for: a nav entry whose asset was never written.

        This is the paper's case exactly. ``rhiza-task paper`` skips without tectonic, the
        build succeeds, zensical reports ``No issues found``, and the site deploys with a
        dead entry in its own navigation -- so the assertion is that the *name* reaches the
        operator, not merely that the count is wrong.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        (cfg.root / "mkdocs.yml").write_text(self.NAV)
        output = cfg.path("book_output")
        for built in ("index.html", "guides/deep/index.html", "bare.html"):
            target = output / built
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x")

        with pytest.raises(Failed, match="1 of 4"):
            book_tasks.book_nav(cfg)
        assert "paper/paper.pdf" in capsys.readouterr().out

    def test_skips_before_the_book_is_built(self, cfg: Config) -> None:
        """Nothing to inspect yet, which is not askable rather than wrong.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "mkdocs.yml").write_text(self.NAV)
        with pytest.raises(Skip, match="no built book"):
            book_tasks.book_nav(cfg)

    def test_skips_when_the_config_declares_no_nav(self, cfg: Config) -> None:
        """A built book and a config with no ``nav:`` measures nothing.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        cfg.path("book_output").mkdir(parents=True, exist_ok=True)
        with pytest.raises(Skip, match="no nav targets"):
            book_tasks.book_nav(cfg)

    def test_is_not_a_prerequisite_of_book(self) -> None:
        """``book`` must not need this gate.

        Half the nav entries here resolve only after the gates that produce them have run,
        and a repository with no tectonic must still build its book -- which is what a skipped
        prerequisite buys. Wiring this into ``book`` would turn that into a failure for every
        consumer documenting a paper it cannot compile, so the omission is the design and a
        test holds it.
        """
        spec = lookup("book")
        assert spec is not None
        assert "book-nav" not in spec.needs

    def test_guards_on_the_mkdocs_config(self) -> None:
        """No ``mkdocs.yml``, no nav to check -- declared as a guard, not re-checked in the body."""
        spec = lookup("book-nav")
        assert spec is not None
        assert any(guard.file == "mkdocs.yml" for guard in spec.guards)


class TestDoctorVersions:
    """doctor.mk's awk version comparison, as two functions."""

    @pytest.mark.parametrize(
        ("output", "expected"),
        [
            ("uv 0.9.2 (abc123 2026-01-01)", (0, 9, 2)),
            ("git version 2.39.5 (Apple Git-154)", (2, 39, 5)),
            ("GNU Make 4.4.1\nBuilt for x86_64", (4, 4, 1)),
            ("no version here", ()),
            ("", ()),
        ],
    )
    def test_parses_the_first_dotted_version(self, output: str, expected: tuple[int, ...]) -> None:
        """One regex replaces five per-tool awk extraction commands.

        Args:
            output: Raw ``--version`` output.
            expected: The parsed version.
        """
        assert parse_version(output) == expected

    @pytest.mark.parametrize(
        ("found", "minimum", "ok"),
        [
            ((0, 9, 2), "0.4.0", True),
            ((0, 4, 0), "0.4.0", True),
            ((0, 3, 9), "0.4.0", False),
            ((2, 39), "2.0.0", True),
            ((1,), "1.0.0", True),
            ((4, 4, 1), "3.8.0", True),
        ],
    )
    def test_compares_versions_component_wise(self, found: tuple[int, ...], minimum: str, ok: bool) -> None:
        """Shorter versions are zero-padded, so ``2.39`` satisfies ``2.0.0``.

        Args:
            found: The installed version.
            minimum: The requirement.
            ok: Whether it should pass.
        """
        assert at_least(found, minimum) is ok


class TestAudit:
    """``audit``: the dependency-advisory scan, outside ``security`` and ``all`` (#244)."""

    def test_exports_the_frozen_lock_then_audits_it(self, cfg: Config, recorder: Recorder) -> None:
        """The lock is what is audited, exported the way ``weekly.yml`` exports it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.audit(cfg)
        export, scan = recorder.calls
        assert export.kind == "uv"
        assert export.args == (
            "export",
            "--frozen",
            "--all-extras",
            "--all-groups",
            "--no-emit-workspace",
            "--no-hashes",
            "--format",
            "requirements-txt",
            "-o",
            python.AUDIT_REQUIREMENTS,
        )
        assert scan.kind == "uvx"
        assert scan.args == ("pip-audit", "-r", python.AUDIT_REQUIREMENTS)
        assert scan.kwargs["python"] == cfg.python_version
        assert (cfg.root / python.AUDIT_REQUIREMENTS).parent.is_dir()

    def test_audits_what_install_selects(self, cfg: Config, recorder: Recorder) -> None:
        """Conflicting extras cannot all be exported, and sync-only flags are refused (#432).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        flags = ("--extra", "new", "--no-install-project", "--group=docs", "--no-dev")
        python.audit(dataclasses.replace(cfg, uv_sync_args=flags))
        export = recorder.calls[0].args
        assert export[2 : export.index("--no-emit-workspace")] == ("--extra", "new", "--group=docs", "--no-dev")

    def test_is_opt_in(self) -> None:
        """No ``needs``, and not a prerequisite of ``all`` -- so no consumer gate changes."""
        spec = lookup("audit", ["python"])
        assert spec.needs == ()
        assert "audit" not in lookup("all", ["python"]).needs

    def test_skips_without_a_lock(self, cfg: Config) -> None:
        """``--frozen`` has nothing to read without ``uv.lock``, so the task skips.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "uv.lock").unlink(missing_ok=True)
        spec = lookup("audit", ["python"])
        assert [guard.file for guard in spec.guards] == ["uv.lock"]
        with pytest.raises(Skip, match=r"uv\.lock"):
            spec.guards[0].check(cfg.root, cfg.folders)


class TestSecurity:
    """python.mk's ``security``."""

    def test_passes_the_ini_when_it_exists(self, cfg: Config, recorder: Recorder) -> None:
        """The shared scan scope is honoured when the project ships one.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".bandit").write_text("[bandit]\n")
        python.security(cfg)
        assert recorder.find("bandit").flags[-2:] == ["--ini", ".bandit"]

    def test_omits_the_ini_when_absent(self, cfg: Config, recorder: Recorder) -> None:
        """A project with no ``.bandit`` still gets a real scan.

        bandit treats a missing ini as a usage error, so passing the flag unconditionally --
        as python.mk does -- turns a configuration gap into a red security gate.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.security(cfg)
        assert "--ini" not in recorder.find("bandit").flags

    def test_provisions_bandit_at_the_pinned_version(self, cfg: Config, recorder: Recorder) -> None:
        """A bare ``bandit`` let a new minor release's checks redden the gate -- see #242.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.security(cfg)
        assert recorder.find("bandit").kwargs["from_"] == f"bandit{cfg.bandit_version}"
        assert cfg.bandit_version.startswith("==")

    def test_a_consumer_can_move_or_drop_the_pin(self, repo: Path, recorder: Recorder) -> None:
        """The pin is a setting, and an empty value is the bare name again.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.security(Config.load(root=repo, bandit_version=">=1.8"))
        assert recorder.find("bandit").kwargs["from_"] == "bandit>=1.8"
        recorder.calls.clear()
        python.security(Config.load(root=repo, bandit_version=""))
        assert recorder.find("bandit").kwargs["from_"] is None


# Every gate tool jebel-quant/rhiza#2003 pinned: the task, the tool, and its version setting.
PINNED_GATE_TOOLS = [
    ("deps", "deptry", "deptry_version"),
    ("docs-coverage", "interrogate", "interrogate_version"),
    ("license", "pip-licenses", "pip_licenses_version"),
    ("complexity", "radon", "radon_version"),
    ("semgrep", "semgrep", "semgrep_version"),
]


class TestGateToolPins:
    """A gate's verdict must not depend on which tool release was newest that day."""

    @staticmethod
    def _requirement(cfg: Config, recorder: Recorder, name: str, tool: str) -> str:
        """Run a gate and return the requirement its tool was provisioned as.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.

        Returns:
            The ``--with`` or ``--from`` requirement, or the bare tool name when unpinned.
        """
        (cfg.root / ".rhiza").mkdir(exist_ok=True)
        (cfg.root / ".rhiza" / "semgrep.yml").write_text("rules: []\n")
        # The recorder runs no radon, so `complexity` skips for want of a report afterwards.
        with contextlib.suppress(Skip):
            lookup(name, ["python"]).run(cfg)
        call = recorder.find(tool)
        if call.kind == "uvx":
            return str(call.kwargs["from_"] or tool)
        (requirement,) = call.kwargs["withs"]
        return str(requirement)

    @pytest.mark.parametrize(("name", "tool", "setting"), PINNED_GATE_TOOLS)
    def test_the_default_is_an_exact_version(
        self, cfg: Config, recorder: Recorder, name: str, tool: str, setting: str
    ) -> None:
        """Each tool is provisioned at the exact version its setting names.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.
            setting: The setting holding its version.
        """
        version = getattr(cfg, setting)
        assert version.startswith("==")
        assert self._requirement(cfg, recorder, name, tool) == f"{tool}{version}"

    @pytest.mark.parametrize(("name", "tool", "setting"), PINNED_GATE_TOOLS)
    @pytest.mark.parametrize("value", [">=1.0", ""])
    def test_a_consumer_can_move_or_drop_the_pin(
        self, repo: Path, recorder: Recorder, name: str, tool: str, setting: str, value: str
    ) -> None:
        """The pin is a setting, and an empty value is the bare name again.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.
            setting: The setting holding its version.
            value: The consumer's value.
        """
        cfg = Config.load(root=repo, **{setting: value})
        assert self._requirement(cfg, recorder, name, tool) == f"{tool}{value}"


class TestPythonDocsCoverage:
    """python.mk's ``docs-coverage``."""

    def test_measures_both_folders_the_gate_claims(self, cfg: Config, recorder: Recorder) -> None:
        """Both the source and the test tree are measured, at the default 100% floor.

        The literal is the assertion that making the floor a setting did not move the
        default: a repo configuring nothing is gated exactly as it was before #1654.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.docs_coverage(cfg)
        call = recorder.find("interrogate")
        assert call.flags[:5] == ["-vv", "--fail-under", "100", "--ignore-init-method", "--ignore-magic"]
        assert call.flags[5:] == ["src", "tests"]

    def test_honours_a_configured_floor(self, cfg: Config, recorder: Recorder) -> None:
        """A repo that cannot reach 100 today says so, rather than shadowing the recipe.

        The point of the setting: ``local.mk`` could already override this gate locally and
        was invisible to CI, so the override passed on a laptop and failed on a runner.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.docs_coverage(replace(cfg, docs_coverage_fail_under=85))
        assert recorder.find("interrogate").flags[:3] == ["-vv", "--fail-under", "85"]

    def test_omits_a_folder_that_is_not_there(self, cfg: Config, recorder: Recorder) -> None:
        """A repository with no test folder is measured on what it has.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        shutil.rmtree(cfg.root / "tests")
        python.docs_coverage(cfg)
        assert recorder.find("interrogate").flags[5:] == ["src"]


class TestPyprojectStructure:
    """quality.mk's ``test-pyproject``: one check, reported loudly."""

    def test_runs_only_the_pyproject_check_verbosely(self, cfg: Config, recorder: Recorder) -> None:
        """A narrower, louder view of the one module ``rhiza-test`` also runs.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.test_pyproject(cfg)
        call = recorder.find("pytest")
        assert call.flags[:3] == ["--pyargs", "pytest_rhiza.checks.test_pyproject", "-v"]
        for loud in ("--tb=long", "--showlocals", "-rA", "--durations=0", "--no-header"):
            assert loud in call.flags
        assert call.kwargs["withs"] == (cfg.pytest_rhiza,)

    def test_omits_the_with_when_the_provider_is_empty(self, cfg: Config, recorder: Recorder) -> None:
        """The narrower gate honours the same opt-out as ``rhiza-test``.

        Two gates disagreeing about where the checks come from would mean a repository
        pointing at its own tree still got the pinned copy from one of them.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        quality.test_pyproject(replace(cfg, pytest_rhiza=""))
        assert recorder.find("pytest").kwargs["withs"] == ()


class TestComplexity:
    """The one Python-layer gate with no make ancestor.

    Every other test here asserts the vector and stops, because the vector is the contract.
    This gate reads a *value* back -- radon's per-block numbers -- so ``uvx`` is patched to
    behave like radon and write a report, and the assertions are about the verdict the task
    reaches from it. Same reason ``capture`` is patched for the Go coverage gate.
    """

    @staticmethod
    def _radon(monkeypatch: pytest.MonkeyPatch, payload: object | None) -> list[tuple[str, ...]]:
        """Patch ``uvx`` to write ``payload`` to the file the task's vector names.

        Args:
            monkeypatch: pytest's patcher.
            payload: The object to serialise as radon's report, or None to write nothing --
                which is how a radon that produced no output is simulated.

        Returns:
            The argument vectors the task passed, tool name first, in invocation order.
        """
        seen: list[tuple[str, ...]] = []

        def fake(tool: str, *args: str, cwd: Path, **kwargs: object) -> int:
            """Record the vector and stand in for radon's ``--output-file``.

            Args:
                tool: The tool name.
                *args: Its arguments.
                cwd: Working directory, unused.
                **kwargs: Ignored.

            Returns:
                0, as a successful radon does.
            """
            seen.append((tool, *args))
            if payload is not None:
                Path(args[args.index("--output-file") + 1]).write_text(json.dumps(payload))
            return 0

        monkeypatch.setattr(python, "uvx", fake)
        return seen

    @staticmethod
    def _block(name: str, score: int, line: int = 10, classname: str | None = None) -> dict[str, object]:
        """Build one entry shaped like radon's JSON blocks.

        Args:
            name: The block's own name.
            score: Its cyclomatic complexity.
            line: The line it starts on.
            classname: The owning class, for a method; omitted entirely for a function,
                because radon omits the key rather than setting it to None.

        Returns:
            A block dict.
        """
        block: dict[str, object] = {"type": "function", "complexity": score, "lineno": line, "name": name}
        if classname is not None:
            block["classname"] = classname
        return block

    def test_asks_radon_for_json_in_a_file(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The vector names ``--json`` and an ``--output-file``, so nothing needs a pipe.

        This is the assertion that keeps the gate free of a capturing ``uvx``: a change that
        reached for a pipe instead would have to change this vector.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        seen = self._radon(monkeypatch, {})
        python.complexity(cfg)
        assert seen[0][:5] == ("radon", "cc", "src", "--json", "--output-file")
        assert Path(seen[0][5]) == cfg.root / "_tests" / "complexity.json"

    def test_passes_when_every_block_is_at_or_below_the_ceiling(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The ceiling is inclusive: a block *at* the maximum is not a finding.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("wide", 15), self._block("narrow", 1)]})
        python.complexity(replace(cfg, complexity_max=15))
        assert "no block above the complexity ceiling of 15" in capsys.readouterr().out

    def test_fails_on_a_block_above_the_ceiling(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One block over the line fails the gate and is named with its file and line.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("sprawling", 16, line=42)]})
        with pytest.raises(Failed, match=r"1 block\(s\) above the complexity ceiling of 15"):
            python.complexity(replace(cfg, complexity_max=15))
        assert "src/a.py:42 sprawling: 16" in capsys.readouterr().out

    def test_honours_a_raised_ceiling(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The ceiling is a setting, so a consumer that wants 20 gets 20.

        The gate would be unusable outside this repository otherwise: 15 is a ceiling for a
        codebase that already argues its C blocks in comments.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("sprawling", 18)]})
        python.complexity(replace(cfg, complexity_max=20))

    def test_reports_a_method_by_its_qualified_name(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A method reads as ``Class.method``, which is how radon's own text output reads.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("check", 20, line=7, classname="Guard")]})
        with pytest.raises(Failed):
            python.complexity(cfg)
        assert "src/a.py:7 Guard.check: 20" in capsys.readouterr().out

    def test_orders_the_worst_block_first(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Findings are ordered by complexity, then by label, so the output is diffable.

        The tie-break matters: dict order follows radon's file walk, so without it the same
        two findings could swap places between runs and read as a change.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(
            monkeypatch,
            {
                "src/b.py": [self._block("tie", 17)],
                "src/a.py": [self._block("worst", 30), self._block("tie", 17)],
            },
        )
        with pytest.raises(Failed, match="3 block"):
            python.complexity(cfg)
        lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("src/")]
        assert [line.rsplit(": ", 1)[1] for line in lines] == ["30", "17", "17"]
        assert lines[1].startswith("src/a.py")

    def test_skips_a_file_radon_could_not_parse(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unparseable file is an error dict, not a list, and is not this gate's finding.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/broken.py": {"error": "invalid syntax"}})
        python.complexity(cfg)
        assert "no block above the complexity ceiling" in capsys.readouterr().out

    def test_skips_when_radon_wrote_no_report(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Nothing measured is a skip, not a pass -- ``--strict`` is what promotes it.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._radon(monkeypatch, None)
        with pytest.raises(Skip, match="radon wrote no report"):
            python.complexity(cfg)

    def test_discards_a_report_left_by_an_earlier_run(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A stale report is removed before radon runs, so it cannot be read as this verdict.

        Reaching Skip rather than Failed is the assertion: the pre-written report says a
        block scores 99, and a gate that re-read it would fail instead.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        stale = cfg.root / "_tests" / "complexity.json"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text(json.dumps({"src/a.py": [self._block("sprawling", 99)]}))

        self._radon(monkeypatch, None)
        with pytest.raises(Skip):
            python.complexity(cfg)


class TestLinks:
    """``links``: lychee ``--offline`` over the README and the docs tree (#246)."""

    def test_checks_the_readme_contributing_and_docs_offline(self, cfg: Config, recorder: Recorder) -> None:
        """Every present input is passed, and the docs glob is left for lychee to expand.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# demo\n")
        (cfg.root / "CONTRIBUTING.md").write_text("# contributing\n")
        (cfg.root / "docs").mkdir()
        quality.links(cfg)
        call = recorder.find("lychee")
        assert call.kind == "tool"
        assert call.flags == ["--offline", "--no-progress", "README.md", "CONTRIBUTING.md", "docs/**/*.md"]

    def test_passes_only_what_exists(self, cfg: Config, recorder: Recorder) -> None:
        """A missing CONTRIBUTING or docs folder is left out rather than handed to lychee.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# demo\n")
        quality.links(cfg)
        assert recorder.find("lychee").flags == ["--offline", "--no-progress", "README.md"]

    def test_follows_the_configured_docs_folder(self, repo: Path, recorder: Recorder) -> None:
        """The glob is built from ``docs_folder``, not a hard-coded ``docs``.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        (repo / "manual").mkdir()
        quality.links(Config.load(root=repo, docs_folder="manual"))
        assert recorder.find("lychee").flags == ["--offline", "--no-progress", "manual/**/*.md"]

    def test_skips_with_nothing_to_check(self, cfg: Config, recorder: Recorder) -> None:
        """No README, no CONTRIBUTING and no docs folder is a skip, not an empty lychee run.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="no README"):
            quality.links(cfg)
        assert not recorder.calls

    def test_is_guarded_on_lychee_and_opt_in(self) -> None:
        """No lychee skips through the guard, and the task is not a prerequisite of ``all``."""
        spec = lookup("links")
        assert [guard.tool for guard in spec.guards] == ["lychee"]
        assert spec.needs == ()
        assert "links" not in lookup("all", ["python"]).needs


# The six gates that read `source_folder` as a tree of Python (#236). `coverage` is not in the
# issue's table, but `--cov=<source_folder>` over a Python-free folder is the same hole.
# Each maps to the tool its body would start, so a test can assert the body never ran.
SOURCE_FOLDER_GATES = {
    "typecheck": "ty",
    "security": "bandit",
    "docs-coverage": "interrogate",
    "complexity": "radon",
    "coverage": "pytest",
    "semgrep": "semgrep",
}


class TestSourceFolderGuards:
    """A ``source_folder`` holding no Python is a skip, so ``--strict`` can fail on it (#236).

    A folder-only guard was satisfied by an empty scaffold or a mistyped setting, and the
    gate then ran against nothing and reported ``ok`` -- a success, which ``--strict`` has no
    way to reject. The glob turns that run into a skip, which it does.
    """

    @staticmethod
    def _empty_source(cfg: Config) -> Config:
        """Strip every ``*.py`` from the fixture's source folder, leaving the folder itself.

        Args:
            cfg: The resolved config.

        Returns:
            A strict config over the same root.
        """
        for module in cfg.path("source_folder").rglob("*.py"):
            module.unlink()
        (cfg.path("source_folder") / "README.md").write_text("no code here\n")
        return Config.load(root=cfg.root, strict=True)

    @pytest.mark.parametrize("name", SOURCE_FOLDER_GATES)
    def test_guard_requires_python_below_the_source_folder(self, cfg: Config, name: str) -> None:
        """The guard names the glob, not only the folder.

        Args:
            cfg: The resolved config.
            name: The gate under test.
        """
        spec = lookup(name, ["python"])
        assert any(g.folder == "source_folder" and g.glob == "*.py" for g in spec.guards)

    @pytest.mark.parametrize("name", SOURCE_FOLDER_GATES)
    def test_python_free_source_folder_fails_under_strict(self, cfg: Config, recorder: Recorder, name: str) -> None:
        """An existing but Python-free ``source_folder`` skips, and ``--strict`` fails it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, so ``install`` runs no real uv.
            name: The gate under test.
        """
        state = run([name], self._empty_source(cfg))
        (result,) = (r for r in state.results if r.name == name)
        assert result.status is Status.FAILED
        assert result.detail == "skipped under --strict: no *.py below 'src'"
        assert SOURCE_FOLDER_GATES[name] not in recorder.tools()

    def test_a_nested_module_satisfies_the_guard(self, cfg: Config) -> None:
        """``Guard.check`` matches with ``rglob``, so a package below ``src/`` counts.

        Args:
            cfg: The resolved config.
        """
        self._empty_source(cfg)
        (cfg.path("source_folder") / "pkg").mkdir()
        (cfg.path("source_folder") / "pkg" / "mod.py").touch()
        quality.PYTHON_SOURCE.check(cfg.root, cfg.folders)


COBERTURA = '<coverage><class name="a" filename="src/a.py"/><class name="b" filename="src/b.py"/></coverage>'
"""Two source files, shaped as coverage.py, cargo-llvm-cov and gocover-cobertura write them."""


def writes_report(monkeypatch: pytest.MonkeyPatch, recorder: Recorder, report: Path, text: str) -> None:
    """Make ``python.uv_run`` record the call and then write *report*, as the tool would.

    Args:
        monkeypatch: pytest's patcher.
        recorder: The uv recorder, which still records the vector.
        report: The file the tool writes.
        text: Its contents.
    """
    recorded = recorder.make("uv_run")

    def fake(*args: str, **kwargs: object) -> int:
        """Record the vector, then write the report.

        Args:
            *args: The tool name and its arguments.
            **kwargs: The keyword arguments.

        Returns:
            The recorder's canned exit status.
        """
        code = recorded(*args, **kwargs)
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text)
        return code

    monkeypatch.setattr(python, "uv_run", fake)


class TestMeasuredCounts:
    """Each gate whose tool reports a count returns it, read from the tool's own report (#236)."""

    def test_test_asks_pytest_for_a_junit_report(self, cfg: Config, recorder: Recorder) -> None:
        """``--junitxml`` is the one pytest report that says how many tests ran.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.test(cfg)
        assert "--junitxml=_tests/junit.xml" in recorder.find("pytest").flags

    def test_test_returns_the_tests_junit_counted(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The count is pytest's own, read back after a passing run.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        junit = '<testsuites><testsuite name="pytest" tests="7"></testsuite></testsuites>'
        writes_report(monkeypatch, recorder, cfg.root / "_tests" / "junit.xml", junit)
        assert python.test(cfg) == Measured(7, "test")

    def test_test_reports_no_count_when_pytest_wrote_no_report(self, cfg: Config, recorder: Recorder) -> None:
        """No report is no count -- not zero, which the runner would act on.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        assert python.test(cfg) is None

    def test_coverage_returns_the_files_cobertura_lists(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Distinct ``filename`` attributes, so a file split over two classes counts once.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        writes_report(monkeypatch, recorder, cfg.root / "_tests" / "coverage.xml", COBERTURA)
        assert python.coverage(cfg) == Measured(2, "file")

    def test_coverage_never_counts_a_stale_report(self, cfg: Config, recorder: Recorder) -> None:
        """A report an earlier run left is removed before the run, not read as this one's.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, standing in for a pytest that wrote nothing.
        """
        (cfg.root / "_tests").mkdir()
        (cfg.root / "_tests" / "coverage.xml").write_text(COBERTURA)
        assert python.coverage(cfg) is None

    def test_complexity_counts_the_files_radon_scored(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A file radon could not parse is reported as an error dict, and is not counted.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        payload = {"src/a.py": [], "src/b.py": [], "src/broken.py": {"error": "invalid syntax"}}
        TestComplexity._radon(monkeypatch, payload)
        assert python.complexity(cfg) == Measured(2, "file")

    def test_a_tool_that_measured_nothing_fails_under_strict(
        self, repo: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End to end: a passing pytest that ran no tests is ``FAILED`` under ``--strict``.

        Args:
            repo: The throwaway repository.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        junit = '<testsuites><testsuite name="pytest" tests="0"></testsuite></testsuites>'
        writes_report(monkeypatch, recorder, repo / "_tests" / "junit.xml", junit)
        state = run(["test"], Config.load(root=repo, strict=True))
        (result,) = (r for r in state.results if r.name == "test")
        assert result.status is Status.FAILED
        assert result.detail == "skipped under --strict: measured 0 tests"
