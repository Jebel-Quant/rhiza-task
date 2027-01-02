"""The Python tasks that run a test suite: ``test``, ``coverage``, ``test-lowest`` and ``test-minimal``."""

from __future__ import annotations

import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import Failed, Measured
from rhiza_task.tasks import pins as pins_module
from rhiza_task.tasks import python

from ..conftest import Recorder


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
        folder = pins_module.TEST_TOOLS_FILE.resolve().parent.relative_to(root).as_posix()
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
