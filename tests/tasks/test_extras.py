"""The tasks in ``rhiza_task.tasks.extras``."""

from __future__ import annotations

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip
from rhiza_task.tasks import extras

from ..conftest import Recorder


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


class TestExtrasGuards:
    """The guards on the optional gates, which is most of what they are."""

    def test_benchmark_runs_the_benchmarks_folder(self, cfg: Config, recorder: Recorder) -> None:
        """The pins are exact, because benchmark results are only comparable within a version.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task.tasks import extras

        (cfg.path("tests_folder") / "benchmarks").mkdir()
        extras.benchmark(cfg)
        call = recorder.find("pytest")
        assert "--benchmark-only" in call.flags
        assert "pytest-benchmark==5.3.1" in call.kwargs["withs"]

    def test_stress_runs_only_marked_tests(self, cfg: Config, recorder: Recorder) -> None:
        """The stress gate selects by marker, and leaves the benchmarks folder uncollected (#423).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        from rhiza_task.tasks import extras

        (cfg.path("tests_folder") / "stress").mkdir()
        extras.stress(cfg)
        assert recorder.find("pytest").flags[1:4] == ["-m", "stress", "--ignore=tests/benchmarks"]
