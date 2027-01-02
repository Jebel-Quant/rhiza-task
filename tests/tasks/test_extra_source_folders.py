"""``extra_source_folders``: more Python the Python gates measure (#272).

One test per task the setting reaches, each asserting the extra folder is in the vector it
would run, plus the default case asserting each vector is unchanged -- the setting is opt-in,
so a consumer configuring nothing must be gated exactly as before.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Skip
from rhiza_task.tasks import python, quality

from ..conftest import Recorder


@pytest.fixture
def extra(repo: Path) -> Config:
    """Return a config whose ``scripts/`` folder holds Python and is listed as an extra.

    Args:
        repo: The repository root.

    Returns:
        The resolved config.
    """
    (repo / "scripts").mkdir()
    (repo / "scripts" / "release.py").write_text("")
    return Config.load(root=repo, extra_source_folders=("scripts",))


class TestSetting:
    """Resolution and validation of the setting itself."""

    def test_defaults_to_nothing_extra(self, cfg: Config) -> None:
        """With no extras, the gates measure ``source_folder`` alone.

        Args:
            cfg: The resolved config.
        """
        assert cfg.extra_source_folders == ()
        assert cfg.source_folders == ("src",)

    def test_lists_source_folder_first(self, extra: Config) -> None:
        """The package comes first, so a vector reads the way it did before the extras.

        Args:
            extra: A config with ``scripts`` listed.
        """
        assert extra.source_folders == ("src", "scripts")

    def test_reads_the_manifest(self, repo: Path) -> None:
        """A ``[tool.rhiza-task]`` list reaches the field as a tuple.

        Args:
            repo: The repository root.
        """
        (repo / "scripts").mkdir()
        (repo / "scripts" / "release.py").write_text("")
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n\n[tool.rhiza-task]\nextra-source-folders = ["scripts"]\n'
        )
        assert Config.load(root=repo).extra_source_folders == ("scripts",)

    @pytest.mark.parametrize(
        ("entry", "problem"),
        [
            ("../elsewhere", "must stay inside the repository root"),
            ("missing", "is not a directory"),
            ("empty", r"holds no \*\.py"),
        ],
    )
    def test_rejects_an_entry_that_would_measure_nothing(self, repo: Path, entry: str, problem: str) -> None:
        """Each way an entry can narrow a gate in silence fails at load, naming the entry.

        Args:
            repo: The repository root.
            entry: The listed folder.
            problem: The expected reason.
        """
        (repo / "empty").mkdir()
        (repo / "empty" / "notes.md").write_text("")
        with pytest.raises(ValueError, match=rf"extra_source_folders entry '{re.escape(entry)}' {problem}"):
            Config.load(root=repo, extra_source_folders=(entry,))

    @pytest.mark.parametrize(
        ("entries", "named", "clash"),
        [
            (("src",), "src", "source_folder 'src'"),
            (("src/rhiza_task/tasks",), "src/rhiza_task/tasks", "source_folder 'src'"),
            ((".",), ".", "source_folder 'src'"),
            (("scripts", "scripts"), "scripts", "entry 'scripts'"),
        ],
    )
    def test_rejects_an_entry_that_overlaps_another_folder(
        self, repo: Path, entries: tuple[str, ...], named: str, clash: str
    ) -> None:
        """An entry equal to, inside or containing a measured folder fails at load (#274).

        Each would hand the gates one file twice, which mypy refuses with an error naming
        no setting at all.

        Args:
            repo: The repository root.
            entries: The listed folders.
            named: The entry the message must name.
            clash: The folder it overlaps, as the message labels it.
        """
        (repo / "src" / "rhiza_task" / "tasks").mkdir(parents=True)
        (repo / "src" / "rhiza_task" / "tasks" / "go.py").write_text("")
        (repo / "scripts").mkdir()
        (repo / "scripts" / "release.py").write_text("")
        pattern = rf"extra_source_folders entry '{re.escape(named)}' overlaps {re.escape(clash)}"
        with pytest.raises(ValueError, match=pattern):
            Config.load(root=repo, extra_source_folders=entries)

    def test_accepts_folders_side_by_side(self, repo: Path) -> None:
        """Two disjoint extras beside ``source_folder`` load: only overlap is refused.

        Args:
            repo: The repository root.
        """
        for name in ("scripts", "tools"):
            (repo / name).mkdir()
            (repo / name / "run.py").write_text("")
        cfg = Config.load(root=repo, extra_source_folders=("scripts", "tools"))
        assert cfg.source_folders == ("src", "scripts", "tools")


class TestDefaultVectorsAreUnchanged:
    """No extras, no change: the vectors read as they did before the setting existed."""

    def test_coverage_names_one_folder(self, cfg: Config) -> None:
        """One ``--cov``, for ``source_folder``.

        Args:
            cfg: The resolved config.
        """
        assert [flag for flag in python.coverage_args(cfg) if flag.startswith("--cov=")] == ["--cov=src"]

    def test_rhiza_test_points_the_doctests_at_source_folder(self, cfg: Config, recorder: Recorder) -> None:
        """``RHIZA_DOCTEST_FOLDERS`` is still the bare folder name.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(replace(cfg, rhiza_checks=("pkg.test_naming",)))
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": "src"}


class TestEveryPythonGateMeasuresTheExtras:
    """Each task in #272's table carries the extra folder in its vector."""

    def test_coverage(self, extra: Config) -> None:
        """One ``--cov`` per folder, so the floor counts the extras' lines too.

        Args:
            extra: A config with ``scripts`` listed.
        """
        assert [flag for flag in python.coverage_args(extra) if flag.startswith("--cov=")] == [
            "--cov=src",
            "--cov=scripts",
        ]

    def test_test_passes_the_coverage_flags(self, extra: Config, recorder: Recorder) -> None:
        """``test`` hands pytest the same flags, the extras included.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        python.test(extra)
        assert "--cov=scripts" in recorder.find("pytest").flags

    @pytest.mark.parametrize("checker", ["ty", "mypy"])
    def test_typecheck(self, extra: Config, recorder: Recorder, checker: str) -> None:
        """Both checkers end their vector with every folder.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
            checker: The configured checker.
        """
        python.typecheck(Config.load(root=extra.root, extra_source_folders=("scripts",), typechecker=checker))
        assert recorder.find(checker).flags[-2:] == ["src", "scripts"]

    def test_security(self, extra: Config, recorder: Recorder) -> None:
        """Bandit scans every folder recursively.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        python.security(extra)
        assert recorder.find("bandit").flags[:3] == ["-r", "src", "scripts"]

    def test_deps(self, extra: Config, recorder: Recorder) -> None:
        """Deptry reads the extras' imports too.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        python.deps(extra)
        assert recorder.find("deptry").flags[:2] == ["src", "scripts"]

    def test_docs_coverage(self, extra: Config, recorder: Recorder) -> None:
        """Interrogate counts the extras' docstrings, before the tests folder.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        python.docs_coverage(extra)
        assert recorder.find("interrogate").flags[5:] == ["src", "scripts", "tests"]

    def test_complexity(self, extra: Config, recorder: Recorder) -> None:
        """Radon scores every folder; the recorder writes no report, so the run skips after.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip):
            python.complexity(extra)
        assert recorder.find("radon").flags[:3] == ["cc", "src", "scripts"]

    def test_semgrep(self, extra: Config, recorder: Recorder) -> None:
        """Semgrep is pointed at every folder.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        (extra.root / ".rhiza").mkdir()
        (extra.root / ".rhiza" / "semgrep.yml").write_text("rules: []\n")
        quality.semgrep(extra)
        assert recorder.find("semgrep").flags[-2:] == ["src", "scripts"]

    def test_rhiza_test(self, extra: Config, recorder: Recorder) -> None:
        """The doctest folders are space-separated, which is how pytest-rhiza splits them.

        Args:
            extra: A config with ``scripts`` listed.
            recorder: The uv recorder.
        """
        (extra.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(replace(extra, rhiza_checks=("pkg.test_naming",)))
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": "src scripts"}
