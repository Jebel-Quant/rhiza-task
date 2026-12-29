"""The optional testing extras: test.mk, as tasks.

Three gates no ``all`` depends on -- ``book`` is the one aggregate that names them, for
their reports -- each needing its own tool and folder convention. They stay separate from
the language layer for the reason test.mk gives: a project should be able to take the Python
gate set without also declaring an opinion on benchmarks, stress runs or property-based
testing.

Each body is one vector plus, for ``hypothesis-test``, a single exit code: pytest's "no
tests collected", which is a skip rather than a failure for a project that has none.
"""

from __future__ import annotations

from ..config import Config
from ..spec import Failed, Guard, Skip, task
from ..uv import uv_run
from .quality import TEST_FILES

PYTEST_NO_TESTS_COLLECTED = 5
"""pytest's "no tests collected".

For ``hypothesis-test`` this is a skip, not a failure: a project with no property-based
tests is a valid project, and the marker expression legitimately matches nothing.
"""


@task(
    "benchmark",
    "run the performance benchmarks",
    section="Testing extras",
    layer="python",
    needs=("install",),
    guards=(Guard("tests_folder", glob="benchmarks/*.py", reason="no benchmarks folder"),),
)
def benchmark(cfg: Config) -> None:
    """Run pytest-benchmark over ``tests/benchmarks``, writing a histogram and JSON.

    The two pins are kept exact: benchmark results are only comparable across runs of the
    same tool version. ``pytest`` is deliberately unpinned, so the benchmark pin must move
    when pytest does -- 5.2.3 read ``node._nodeid``, which pytest 9.2 removed.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When the folder holds no test, only a ``conftest.py`` say. As a failure it kept
            ``book`` from being built (#401).
        Failed: When a benchmark fails.
    """
    (cfg.root / "_tests" / "benchmarks").mkdir(parents=True, exist_ok=True)
    code = uv_run(
        "pytest",
        f"{cfg.tests_folder}/benchmarks/",
        "--benchmark-only",
        "--benchmark-histogram=_tests/benchmarks/histogram",
        "--benchmark-json=_tests/benchmarks/results.json",
        cwd=cfg.root,
        withs=("pytest", "pytest-benchmark==5.3.1", "pygal==3.1.0"),
        check=False,
    )
    _outcome(code, nothing="no benchmarks collected", failed="benchmarks failed")


@task(
    "hypothesis-test",
    "run the property-based tests",
    section="Testing extras",
    layer="python",
    needs=("install",),
    guards=(TEST_FILES,),
)
def hypothesis_test(cfg: Config) -> None:
    """Run the Hypothesis-marked tests with statistics and a fixed seed.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When no test carries either marker. The guard cannot ask that: it sees that
            there are test files, not what is marked in them. Returning instead reported
            ``ok``, which ``--strict`` had no way to reject (#344).
        Failed: When a property test fails.
    """
    (cfg.root / "_tests" / "hypothesis").mkdir(parents=True, exist_ok=True)
    code = uv_run(
        "pytest",
        f"--ignore={cfg.tests_folder}/benchmarks",
        "-v",
        "--hypothesis-show-statistics",
        "--hypothesis-seed=0",
        "-m",
        "hypothesis or property",
        "--tb=short",
        "--html=_tests/hypothesis/report.html",
        cwd=cfg.root,
        withs=("pytest", "hypothesis", "pytest-html"),
        check=False,
    )
    _outcome(code, nothing="no hypothesis/property tests collected", failed="property tests failed")


@task(
    "stress",
    "run the stress and load tests",
    section="Testing extras",
    layer="python",
    needs=("install",),
    guards=(Guard("tests_folder", glob="stress/*.py", reason="no stress folder"),),
)
def stress(cfg: Config) -> None:
    """Run the stress-marked tests.

    The benchmarks folder is left out, as in ``hypothesis-test``: pytest imports every file
    before it looks at markers, and a benchmark may import ``pytest_benchmark``, which only
    ``benchmark`` provisions. That failed this task, and ``book`` with it (#423).

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When no test carries the ``stress`` marker, which the guard cannot see (#401).
        Failed: When a stress test fails.
    """
    (cfg.root / "_tests" / "stress").mkdir(parents=True, exist_ok=True)
    code = uv_run(
        "pytest",
        "-v",
        "-m",
        "stress",
        f"--ignore={cfg.tests_folder}/benchmarks",
        "--tb=short",
        "--html=_tests/stress/report.html",
        cwd=cfg.root,
        withs=("pytest", "pytest-html"),
        check=False,
    )
    _outcome(code, nothing="no tests marked `stress` collected", failed="stress tests failed")


def _outcome(code: int, nothing: str, failed: str) -> None:
    """Turn pytest's exit status into the gate's.

    Args:
        code: The exit status.
        nothing: What to say when pytest collected no test.
        failed: What to say for any other failure.

    Raises:
        Skip: When nothing was collected, so nothing was measured.
        Failed: On any other non-zero status.
    """
    if code == PYTEST_NO_TESTS_COLLECTED:
        raise Skip(nothing)
    if code:
        raise Failed(code, failed)
