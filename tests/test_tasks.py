"""The task bodies, and specifically the behaviours the make recipes expressed in shell.

Every test asserts on the argument vector that *would* have been executed, which is what
the make recipes said in ``$$``-escaped shell.
"""

from __future__ import annotations

import contextlib
import json
import runpy
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import Failed, Measured, Skip, lookup
from rhiza_task.tasks import book as book_tasks
from rhiza_task.tasks import extras, python, quality

# Aliased: the tests bind local `fences` lists all over this file, and the module would
# shadow them.
from rhiza_task.tasks import fences as fence_checker
from rhiza_task.tasks.doctor import at_least, parse_version

from .conftest import Recorder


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
        assert set(python.PYTEST_WITHS) <= set(call.kwargs["withs"])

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
        assert list(call.kwargs["withs"]) == ["pytest>=9.1.0"]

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


class TestHypothesis:
    """test.mk's ``hypothesis-test``."""

    def test_no_tests_collected_is_not_a_failure(self, cfg: Config, recorder: Recorder) -> None:
        """A project with no property tests is a valid project.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        recorder.codes = [extras.PYTEST_NO_TESTS_COLLECTED]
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


class TestBook:
    """book.mk's ``book``."""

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
        assert "genbadge[coverage]" in recorder.tools()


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
        assert book_tasks._nav_targets(self.NAV) == [
            "index.md",
            "guides/deep.md",
            "paper/paper.pdf",
            "bare.md",
        ]

    def test_returns_nothing_without_a_nav_block(self) -> None:
        """A config with no ``nav:`` declares no targets, which is not an error."""
        assert book_tasks._nav_targets("site_name: demo\nextra: {}\n") == []

    def test_ignores_a_nav_written_as_a_mapping(self) -> None:
        """An entry with no ``- `` yields no target, rather than a mis-sliced one.

        Writing ``nav:`` as a mapping instead of a list is a real mkdocs mistake, and the
        branch that skips it is load-bearing rather than defensive: without it the line falls
        through to ``stripped[2:]``, which would strip two characters off the *title* and
        report ``index.md`` as a target it never actually found. Failing to parse is fine
        here; inventing a target is not, because this gate's whole output is a list of names.
        """
        assert book_tasks._nav_targets("nav:\n  Home: index.md\n") == []

    def test_markdown_resolves_to_either_built_form(self) -> None:
        """A page may be published as ``x.html`` or ``x/index.html``; an asset only as itself.

        Which of the two applies is mkdocs's ``use_directory_urls``, and this gate has no
        opinion on it -- accepting either answers "was the page built", which is the question.
        """
        assert book_tasks._built_candidates("faq.md") == ("faq.html", "faq/index.html")
        assert book_tasks._built_candidates("paper/paper.pdf") == ("paper/paper.pdf",)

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
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "-o",
            python.AUDIT_REQUIREMENTS,
        )
        assert scan.kind == "uvx"
        assert scan.args == ("pip-audit", "-r", python.AUDIT_REQUIREMENTS)
        assert (cfg.root / python.AUDIT_REQUIREMENTS).parent.is_dir()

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


class TestDocsExamples:
    """``docs-examples``: the fence parser, the six checks, and the inventory.

    Hermetic like the rest of the suite. ``bash`` and ``uv_run`` are both patched, so the
    tests assert the argument vector each check *would* run -- ``bash -n`` over a throwaway
    script, ``uv run python`` over a generated one -- rather than provisioning either. That
    matters more here than elsewhere: this gate's whole job is to run other people's code,
    and a test that really ran it would execute the repository's own documentation.

    The toml check is the one exception, and it is asserted directly: :mod:`tomllib` is stdlib
    at this package's Python floor, so there is no subprocess to stand in for and no vector to
    assert -- the parse either happens in-process or the interpreter could not have run the
    test.
    """

    @staticmethod
    def _docs(cfg: Config, name: str, text: str) -> None:
        """Write one markdown file into the docs folder.

        Args:
            cfg: The resolved config.
            name: File name, e.g. ``guide.md``.
            text: The file's content.
        """
        folder = cfg.path("docs_folder")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)

    @staticmethod
    def _bash(monkeypatch: pytest.MonkeyPatch, code: int, stderr: str = "") -> list[list[str]]:
        """Patch out the ``bash -n`` probe and collect the vectors it would have run.

        Args:
            monkeypatch: pytest's patcher.
            code: The exit status every probe reports.
            stderr: The stderr every probe reports.

        Returns:
            The recorded argument vectors, appended to as the gate runs.
        """
        seen: list[list[str]] = []
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: "/bin/bash")

        def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            """Record the vector and report the canned outcome.

            Args:
                argv: The argument vector.
                **_kwargs: Ignored.

            Returns:
                A completed process carrying the canned status and stderr.
            """
            seen.append(argv)
            return subprocess.CompletedProcess(argv, code, "", stderr)

        monkeypatch.setattr(fence_checker.subprocess, "run", fake_run)
        return seen

    def test_dedents_a_fence_indented_inside_an_admonition(self) -> None:
        """A fence indented by an admonition compiles, because the body is dedented.

        Without the dedent every fence inside an mkdocs admonition or content tab is an
        ``IndentationError``, which would be a finding against this checker rather than the
        documentation -- and this repository's docs indent eight of them.
        """
        fences = fence_checker._fences("docs/x.md", '!!! tip "t"\n\n    ```python\n    x = 1\n    ```\n')
        assert [(f.line, f.language, f.code) for f in fences] == [(3, "python", "x = 1")]
        assert fence_checker._syntax_violations(fences) == []

    def test_keeps_only_the_language_from_an_attributed_fence(self) -> None:
        """``python title="x"`` is a python fence, and an unlabelled one carries no language.

        The opening pattern is permissive for a reason worth pinning: were it to miss an
        attributed fence, that fence's *closing* backticks would be read as the next opening
        one and every language after it would be wrong.
        """
        fences = fence_checker._fences("d.md", '```python title="a.py"\nx = 1\n```\n\n```\nplain\n```\n')
        assert [f.language for f in fences] == ["python", ""]

    def test_reports_a_python_fence_that_does_not_parse(self) -> None:
        """A malformed python fence is a violation, and a mere fragment is not.

        ``guards = (Guard("source_folder"),)`` in ``adding_a_task.md`` never imports
        ``Guard``, so resolving names would report the documentation as broken when it is
        only partial.
        """
        fences = fence_checker._fences("d.md", "```python\nx = (1,\n```\n\n```python\ny = Undefined(1)\n```\n")
        violations = fence_checker._syntax_violations(fences)
        assert len(violations) == 1
        # Line 2, the offending code, not line 1 where the fence opens.
        assert violations[0].startswith("d.md:2: python fence does not parse:")

    def test_reports_a_shell_fence_that_does_not_parse(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A non-zero ``bash -n`` is a violation, and the throwaway path is not in the message.

        bash reports against the scratch file and its own line numbers, neither of which the
        reader can act on; the fence's real location is the prefix instead.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Scratch directory for the throwaway script.
        """
        seen = self._bash(monkeypatch, 2, f"{tmp_path / 'fence.sh'}: line 2: syntax error\n")
        fences = fence_checker._fences("d.md", "```bash\nif true\n```\n")
        violations = fence_checker._shell_violations(fences, "/bin/bash", tmp_path)
        assert seen[0][:2] == ["/bin/bash", "-n"]
        assert violations == ["d.md:1: shell fence does not parse: fence: line 2: syntax error"]

    def test_falls_back_to_the_exit_status_when_bash_says_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A failure with empty stderr still reports, rather than producing an empty message.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Scratch directory for the throwaway script.
        """
        self._bash(monkeypatch, 2, "")
        fences = fence_checker._fences("d.md", "```sh\nif true\n```\n")
        violations = fence_checker._shell_violations(fences, "/bin/bash", tmp_path)
        assert violations == ["d.md:1: shell fence does not parse: exit 2"]

    def test_reports_a_toml_fence_that_does_not_parse(self) -> None:
        """A malformed toml fence is a violation, and a table-less fragment is not.

        The fragment half is the one that matters: most toml under ``docs/`` is a handful of
        ``key = value`` lines quoted out of a ``[tool.rhiza-task]`` table, and rejecting those
        would report the documentation as broken for being an excerpt.
        """
        fences = fence_checker._fences(
            "d.md",
            "```toml\n[tool.rhiza-task\n```\n\n```toml\ncoverage_fail_under = 100\n```\n",
        )
        violations = fence_checker._toml_violations(fences)
        assert len(violations) == 1
        assert violations[0].startswith("d.md:1: toml fence does not parse:")

    def test_treats_a_tree_with_no_yaml_fence_as_nothing_to_provision(self, cfg: Config, recorder: Recorder) -> None:
        """No yaml fence means no subprocess at all, rather than an empty one.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which must stay empty.
        """
        fences = fence_checker._fences("d.md", "```python\nx = 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, cfg.root) == []
        assert recorder.tools() == []

    def test_provisions_a_yaml_parser_rather_than_depending_on_one(self, cfg: Config, recorder: Recorder) -> None:
        """The yaml check runs ``uv run --no-project --with pyyaml python <script>``.

        ``rhiza-task`` is a published CLI, so a runtime dependency is an install cost every
        consumer pays on every invocation. Two fences in this repository's own docs do not
        justify one, which is why the parser is provisioned for the length of a single call.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        # None, not []: uv_run is recorded rather than run, so the report file never appears --
        # which is exactly the "could not measure" case, and must not read as "all sound".
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        call = recorder.find("python")
        assert call.kind == "uv_run"
        assert call.flags == ["_tests/docs-examples/fence_yaml.py"]
        assert call.kwargs["withs"] == ("pyyaml",)
        assert call.kwargs["no_project"] is True
        # The fence reaches the parser as a file, so no escaping can corrupt indentation.
        assert (scratch / "yaml" / "0000.yaml").read_text() == "a: 1"
        assert (scratch / "yaml" / "index.txt").read_text() == "d.md:1"

    def test_returns_the_violations_the_yaml_parser_reported(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A report file written by the subprocess becomes one violation per line.

        ``uv_run`` is patched with a stand-in producing the *effect* the real script has --
        the report file -- which covers the path the verdict depends on without a parser.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)

        def fake_uv_run(*_args: object, **_kwargs: object) -> int:
            """Write both markers the provisioned script would have written.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Returns:
                Zero, as the script does whatever it found.
            """
            (scratch / "yaml" / "started.txt").write_text("ok")
            (scratch / "yaml" / "report.txt").write_text("d.md:1: yaml fence does not parse: bad\n")
            return 0

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        fences = fence_checker._fences("d.md", "```yaml\na: '\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) == ["d.md:1: yaml fence does not parse: bad"]

    def test_fails_when_the_yaml_checker_starts_and_does_not_finish(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A crash after ``import yaml`` is this repo's bug, so it is a violation, not a skip.

        The case the two marker files exist for. ``uv`` exits non-zero both when it cannot
        resolve pyyaml and when the script it provisioned dies, so the status cannot tell a
        missing network from a broken checker -- and before ``started.txt`` this returned None
        and reported itself as "parser unavailable", which is a pass.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)

        def fake_uv_run(*_args: object, **_kwargs: object) -> int:
            """Write only the started marker, as a script dying mid-run would leave it.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Returns:
                A non-zero status, as a crashing script does.
            """
            (scratch / "yaml" / "started.txt").write_text("ok")
            return 1

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        violations = fence_checker._yaml_violations(fences, cfg, scratch)
        assert violations == ["fence_yaml.py: the yaml checker started and did not finish (exit 1)"]

    def test_discards_a_started_marker_left_by_an_earlier_run(self, cfg: Config, recorder: Recorder) -> None:
        """A stale start marker is removed, so an unprovisionable run cannot look like a crash.

        Without the unlink the previous run's marker would survive, `report.txt` would be
        absent, and a machine with no network would be reported as a broken checker -- the
        distinction the markers exist to draw, inverted.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which records rather than running the script.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "yaml").mkdir(parents=True, exist_ok=True)
        (scratch / "yaml" / "started.txt").write_text("last time")
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        assert recorder.tools() == ["python"]

    def test_discards_a_yaml_report_left_by_an_earlier_run(self, cfg: Config, recorder: Recorder) -> None:
        """A stale report is removed first, so its verdict cannot be read as this run's.

        Without the unlink a run whose parser could not be provisioned would return the
        *previous* run's violations, which is worse than either honest answer.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which records rather than runs the script.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "yaml").mkdir(parents=True, exist_ok=True)
        (scratch / "yaml" / "report.txt").write_text("d.md:9: last time's verdict\n")
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        assert recorder.tools() == ["python"]

    def test_counts_yaml_fences_as_unchecked_when_the_parser_is_unavailable(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unprovisionable parser leaves the yaml fences counted, not assumed sound.

        The same rule the missing-bash line follows: a fact about the machine must not fail
        the gate, and must not be reported as coverage either.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which stands in for the unprovisionable parser.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```yaml\na: 1\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "yaml parser unavailable: 1 yaml fence(s) went unchecked" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert recorder.tools() == ["python"]

    def test_counts_the_toml_and_yaml_fences_in_the_inventory_line(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The summary names all five kinds, so a reader can see which half was measured.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        monkeypatch.setattr(fence_checker, "_yaml_violations", lambda *_args: [])
        self._docs(cfg, "g.md", "```toml\nx = 1\n```\n\n```yaml\na: 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "0 pycon, 0 python, 0 shell, 1 toml, 1 yaml" in out
        assert "1 file(s), 2 fence(s): 2 checked" in out

    @staticmethod
    def _doctest_in_process(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
        """Stand ``uv_run`` in for by running the pycon driver in this process.

        Hermetic still -- no subprocess starts -- but the *real* driver runs, so these tests
        assert what doctest reports rather than a canned report. That is the part worth
        asserting: the line arithmetic and the ELLIPSIS flag live in the generated script, and
        a fake that wrote ``report.json`` itself would test neither. The examples fed to it
        are arithmetic and prints, so running them here registers nothing.

        Args:
            monkeypatch: pytest's patcher.

        Returns:
            The positional arguments of each call, appended to as the gate runs.
        """
        calls: list[tuple[object, ...]] = []

        def fake_uv_run(*args: object, cwd: Path, **_kwargs: object) -> int:
            """Run the generated driver in-process, as ``uv run python <script>`` would.

            Args:
                *args: The tool and the script's repository-relative path.
                cwd: The repository root.
                **_kwargs: Ignored.

            Returns:
                Zero, as the driver does whatever it found.
            """
            calls.append(args)
            runpy.run_path(str(cwd / str(args[1])), run_name="__main__")
            return 0

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        return calls

    def test_a_passing_pycon_fence_is_doctested_and_counted(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Every pycon fence of a file runs as one doctest, so a name carries across fences.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        calls = self._doctest_in_process(monkeypatch)
        self._docs(cfg, "g.md", "```pycon\n>>> v = 7\n```\n\nprose\n\n```pycon\n>>> print(v * 6)\n42\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "2 pycon, 0 python, 0 shell, 0 toml, 0 yaml" in out
        assert "1 file(s), 2 fence(s): 2 checked" in out
        # One run for the whole tree, in the project environment -- not `--no-project`, since
        # the examples import the package.
        assert calls == [("python", "_tests/docs-examples/pycon_fences.py")]

    def test_reports_stale_pycon_output_at_the_example_line(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A stale output fails the gate, located at the ``>>>`` line that printed it.

        The file line, not the fence's or the doctest's own offset: line 6 is the second
        example of the second fence, which is only right if the fence's opening line is added
        to doctest's zero-based position within the body.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._doctest_in_process(monkeypatch)
        self._docs(cfg, "g.md", "```pycon\n>>> v = 1\n```\n\n```pycon\n>>> v\n1\n>>> v + 1\n3\n```\n")
        with pytest.raises(Failed, match="1 broken example"):
            quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "docs/g.md:8: pycon output is stale" in out
        assert "expected: '3'" in out
        assert "actual:   '2'" in out

    def test_reports_an_example_that_raises(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unexpected exception is a violation naming its type, at the example's line.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>> 1 / 0\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        assert fence_checker._pycon_violations([fences], cfg, scratch) == [
            "d.md:2: pycon example raised ZeroDivisionError: division by zero"
        ]

    def test_ellipsis_matches_the_varying_part_of_an_output(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """``...`` in an expected output matches anything, and elsewhere comparison is exact.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>> print('at 0x7f3a, done')\nat ..., done\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        assert fence_checker._pycon_violations([fences], cfg, scratch) == []

    def test_reports_a_pycon_fence_with_malformed_prompts(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A prompt doctest cannot parse is a violation, and the file's other fences still run.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>>x = 1\n```\n\n```pycon\n>>> 2\n3\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        violations = fence_checker._pycon_violations([fences], cfg, scratch)
        assert len(violations) == 2
        assert violations[0].startswith("d.md:1: pycon fence is malformed:")
        assert violations[1].startswith("d.md:6: pycon output is stale")

    def test_a_skipped_pycon_fence_is_not_run_and_is_counted_as_unchecked(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``+RHIZA_SKIP`` keeps a fence out of the doctest, and the inventory says so.

        The fence would fail if run, so a pass proves it was not; and the only other fence
        is python, so no driver is started at all.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which would record a driver run.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```pycon +RHIZA_SKIP\n>>> 1\n2\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "0 pycon, 1 python" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert "1 fence(s) not checkable: 1 pycon +RHIZA_SKIP" in out
        assert recorder.tools() == []

    def test_a_result_block_is_counted_as_unchecked_and_not_run(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A legacy ``result`` block is named on the unchecked line, never diffed. See #196.

        The block disagrees with its python on purpose, so a pass proves nothing ran it --
        and the unchecked line is what keeps the retirement visible rather than silent.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which would record a run of the python above it.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nprint('one')\n```\n\n```result\ntwo\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert "1 fence(s) not checkable: 1 result" in out
        assert recorder.tools() == []

    def test_a_pycon_driver_that_writes_no_report_is_a_violation(self, cfg: Config, recorder: Recorder) -> None:
        """A run that did not finish documents nothing, so it fails rather than passes.

        The recorder runs nothing, which is exactly a driver that never wrote its report --
        and a report left by an earlier run is removed first, so it cannot stand in.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "pycon").mkdir(parents=True)
        (scratch / "pycon" / "report.json").write_text("[]")
        fences = fence_checker._fences("d.md", "```pycon\n>>> 1\n1\n```\n")
        assert fence_checker._pycon_violations([fences], cfg, scratch) == [
            "pycon_fences.py: the pycon checker did not finish (exit 0)"
        ]
        assert recorder.tools() == ["python"]

    def test_skips_when_the_docs_folder_holds_no_checkable_fence(
        self, cfg: Config, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A tree of ``mermaid`` and unlabelled fences measured nothing, so it skips.

        Passing would be the failure this gate exists to prevent: 100 percent docstring
        coverage over documentation carrying nothing runnable already reads as green.

        ``mermaid`` rather than the ``toml`` this used to use: toml is checked now, so a toml
        fence is no longer an example of something nothing looks at. Keeping it would have
        left a test asserting a skip that the gate is right not to take.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        self._docs(cfg, "conf.md", "```mermaid\ngraph TD;\n```\n\n```\nplain\n```\n")
        with pytest.raises(Skip, match="no checkable fence"):
            quality.docs_examples(cfg)
        assert "2 fence(s) not checkable: 1 (none), 1 mermaid" in capsys.readouterr().out

    def test_counts_shell_fences_as_unchecked_when_bash_is_absent(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No bash means the shell fences go uncounted as checked, and the gate says so.

        A stock Windows runner has no bash, and Windows is in the matrix deliberately. That
        is a fact about the machine, so it must not fail the gate -- the same reasoning as a
        tool guard raising Skip.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```bash\nls\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "bash not found: 1 shell fence(s) went unchecked" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out

    def test_fails_on_a_broken_fence_and_names_it(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One unparseable fence fails the gate, with its file and line in the output.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nx = (1,\n```\n")
        with pytest.raises(Failed, match="1 broken example"):
            quality.docs_examples(cfg)
        assert "docs/g.md:2: python fence does not parse" in capsys.readouterr().out

    def test_passes_a_clean_tree_and_checks_the_shell_fences(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """With bash present every shell fence is probed, and a clean tree passes.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        seen = self._bash(monkeypatch, 0)
        self._docs(cfg, "a.md", "```bash\nls\n```\n")
        self._docs(cfg, "b.md", "```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        assert len(seen) == 1
        assert "2 file(s), 2 fence(s): 2 checked" in capsys.readouterr().out

    def test_checks_the_readme_data_fences_and_not_its_code_fences(self, cfg: Config) -> None:
        """README contributes toml and yaml only, because pytest-rhiza owns its code fences.

        The division is by *language* rather than by file, which is what lets both gates cover
        README without two of them reporting one fact. pytest-rhiza's
        ``test_readme_validation`` parses the python and shell fences; its module has no
        reference to toml or yaml, which is the gap this closes.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "README.md").write_text(
            "```python\nx = 1\n```\n\n```bash\nls\n```\n\n```toml\na = 1\n```\n\n```yaml\nb: 2\n```\n"
        )
        found = fence_checker._readme_fences(cfg)
        assert [fence.language for fence in found] == ["toml", "yaml"]

    def test_tolerates_a_repository_with_no_readme(self, cfg: Config) -> None:
        """A missing README is not a failure: this gate's subject is the docs tree.

        Args:
            cfg: The resolved config.
        """
        assert not (cfg.root / "README.md").exists()
        assert fence_checker._readme_fences(cfg) == []

    def test_fails_on_a_broken_readme_toml_fence_and_names_both_scopes(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A malformed toml fence in README fails the gate, and the summary names README.

        The summary matters as much as the failure. Data fences are checked in two places now,
        so a message naming only the docs folder would point a reader at the wrong file for
        half of what it reports.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nx = 1\n```\n")
        (cfg.root / "README.md").write_text("```toml\n[tool.rhiza-task\n```\n")
        with pytest.raises(Failed, match=r"under docs and README\.md"):
            quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "README.md:1: toml fence does not parse" in out
        assert "README.md: 1 data fence(s) checked" in out

    def test_measures_the_readme_even_when_the_docs_tree_has_nothing(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A README data fence is a measurement, so the gate passes rather than skipping.

        Skipping would say "nothing was checked" while a toml fence had just been parsed --
        the inverse of the silent-pass this gate exists to prevent, and just as untrue.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```mermaid\ngraph TD;\n```\n")
        (cfg.root / "README.md").write_text("```toml\na = 1\n```\n")
        quality.docs_examples(cfg)
        assert "README.md: 1 data fence(s) checked" in capsys.readouterr().out

    def test_is_guarded_on_the_docs_folder(self, cfg: Config) -> None:
        """A repository with no docs tree skips through the guard, rather than failing.

        Args:
            cfg: The resolved config.
        """
        spec = lookup("docs-examples")
        assert [guard.folder for guard in spec.guards] == ["docs_folder"]
        with pytest.raises(Skip, match="docs_folder"):
            spec.guards[0].check(cfg.root, cfg.folders)

    def test_needs_install_because_the_examples_import_the_project(self) -> None:
        """The executed half imports the project's own packages, as ``rhiza-test`` does."""
        assert lookup("docs-examples").needs == ("install",)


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
