"""The examples in docstrings, as ``rhiza-test`` runs them."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed
from rhiza_task.tasks import docstrings, quality
from rhiza_task.tasks.pins import PYTEST_PINS

from ..conftest import Recorder


class TestDocstrings:
    """What is handed to pytest, and what its answer means."""

    def test_the_examples_in_docstrings_are_run(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Where there is Python, without the files that are data, and with what is beside a script.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        for name in ("lib/demo/a.py", "lib/demo/deep/templates/b.py"):
            (cfg.root / name).parent.mkdir(parents=True, exist_ok=True)
            (cfg.root / name).touch()
        cfg = replace(cfg, source_folder="lib")
        for inherited in ("", "elsewhere"):
            monkeypatch.setenv("PYTHONPATH", inherited)
            monkeypatch.setenv("RHIZA_DOCTEST_EXCLUDE", "lib/**/templates /nowhere")
            recorder.calls.clear()
            quality.rhiza_test(cfg)
            call = recorder.calls[1]
            ignored = f"--ignore={Path('lib/demo/deep/templates')}"
            assert call.flags == [*docstrings.DOCTEST_ARGS, ignored, "lib"]
            assert call.kwargs["withs"] == PYTEST_PINS
            paths = [str(cfg.root / "lib"), *([inherited] if inherited else [])]
            assert call.kwargs["env"] == {"PYTHONPATH": os.pathsep.join(paths)}

    def test_what_pytest_says_about_the_examples_decides(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A wrong one fails the gate, and having none is fine.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        (cfg.root / "src").mkdir(exist_ok=True)
        (cfg.root / "src" / "a.py").touch()
        recorder.codes = [5]
        quality.rhiza_test(cfg)
        assert "no docstring has an example" in capsys.readouterr().out
        recorder.codes = [1]
        with pytest.raises(Failed, match="an example in a docstring failed"):
            quality.rhiza_test(cfg)

    def test_a_project_without_python_has_no_docstrings(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Said aloud in a Python project, whose source folder may be misspelled.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(replace(cfg, source_folder="nowhere"))
        assert "no *.py below 'nowhere'" in capsys.readouterr().out
        quality.rhiza_test(replace(cfg, layers=("go",)))
        assert "no *.py" not in capsys.readouterr().out
        assert "pytest" not in recorder.tools()
