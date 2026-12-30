"""The tasks in ``rhiza_task.tasks.paper``."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import REGISTRY, Skip
from rhiza_task.tasks import paper as paper_tasks

from ..conftest import Recorder


class TestPaper:
    """paper.mk, minus the one downstream repository it named."""

    @pytest.fixture
    def papers(self, repo) -> Callable[..., None]:
        """Return a helper that writes ``.tex`` files into the paper folder.

        Args:
            repo: The repository root.

        Returns:
            A callable taking filenames.
        """

        def write(*names: str) -> None:
            """Create the named files under ``docs/paper``.

            Args:
                *names: File names to create.
            """
            folder = repo / "docs" / "paper"
            folder.mkdir(parents=True, exist_ok=True)
            for name in names:
                (folder / name).write_text("\\documentclass{article}\\begin{document}\\end{document}\n")

        return write

    def test_prefers_main_then_paper_then_alphabetical(self, repo, papers) -> None:
        """The replacement for ``if [ -f docs/paper/basanos.tex ]``.

        Args:
            repo: The repository root.
            papers: The paper-writing helper.
        """
        folder = repo / "docs" / "paper"
        papers("zeta.tex", "alpha.tex")
        assert paper_tasks.main_document(folder).name == "alpha.tex"
        papers("paper.tex")
        assert paper_tasks.main_document(folder).name == "paper.tex"
        papers("main.tex")
        assert paper_tasks.main_document(folder).name == "main.tex"

    def test_nested_tex_files_are_not_candidates(self, repo, papers) -> None:
        """Chapters under a subdirectory are inputs, not root documents.

        Args:
            repo: The repository root.
            papers: The paper-writing helper.
        """
        papers("main.tex")
        chapters = repo / "docs" / "paper" / "chapters"
        chapters.mkdir()
        (chapters / "aaa.tex").write_text("chapter\n")
        assert paper_tasks.main_document(repo / "docs" / "paper").name == "main.tex"

    def test_compiles_in_the_paper_folder(self, repo, recorder: Recorder, present: set[str], papers) -> None:
        """Run tectonic with the folder as cwd, so its output lands beside the source.

        The vector is the document and one flag, which is the point of the engine change:
        convergence and bibtex are tectonic's own loop, so neither is asked for, and there is
        no interaction mode to pin because tectonic never prompts.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
            papers: The paper-writing helper.
        """
        present.add("tectonic")
        papers("main.tex")
        state = runner.run(["paper"], Config.load(root=repo))
        assert state.results[0].status is Status.OK
        call = recorder.find("tectonic")
        assert call.flags == ["--keep-logs", "main.tex"]
        assert call.kwargs["cwd"] == repo / "docs" / "paper"

    def test_skips_without_tectonic(self, repo, recorder: Recorder, present: set[str], papers) -> None:
        """No engine on the machine is a skip, not a failure -- and runs nothing.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set, left empty.
            papers: The paper-writing helper.
        """
        papers("main.tex")
        state = runner.run(["paper"], Config.load(root=repo))
        assert state.results[0].status is Status.SKIPPED
        assert "tectonic not found" in state.results[0].detail
        assert recorder.calls == []

    def test_skips_a_folder_with_no_tex(self, repo, recorder: Recorder, present: set[str]) -> None:
        """An adopted-but-unused bundle skips rather than failing.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("tectonic")
        (repo / "docs" / "paper").mkdir(parents=True)
        state = runner.run(["paper"], Config.load(root=repo))
        assert state.results[0].status is Status.SKIPPED
        assert recorder.calls == []

    def test_clean_skips_without_a_paper_folder(self, cfg: Config, recorder: Recorder) -> None:
        """Cleaning a folder that does not exist reports that rather than failing.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="paper_folder"):
            paper_tasks.paper_clean(cfg)
        assert recorder.calls == []

    def test_clean_needs_no_tool(self, repo, recorder: Recorder, present: set[str], papers) -> None:
        """The engine has no clean subcommand, so this one is Python and runs nothing.

        ``present`` is left empty deliberately: a machine that cannot compile the paper can
        still tidy up after one, which delegating to a driver never allowed.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set, left empty.
            papers: The paper-writing helper.
        """
        folder = repo / "docs" / "paper"
        papers("main.tex")
        for name in ("main.pdf", "main.log", "main.aux", "main.synctex.gz"):
            (folder / name).write_text("x")

        state = runner.run(["paper-clean"], Config.load(root=repo))

        assert state.results[0].status is Status.OK
        assert recorder.calls == []
        assert sorted(p.name for p in folder.iterdir()) == ["main.tex"]

    def test_clean_keeps_a_pdf_no_document_claims(self, repo, recorder: Recorder, papers) -> None:
        """A committed figure has no ``.tex`` of its own and must survive the clean.

        The reason the sweep is scoped by document stem: an extension sweep would delete
        checked-in artwork, which no rebuild brings back.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            papers: The paper-writing helper.
        """
        folder = repo / "docs" / "paper"
        papers("main.tex")
        (folder / "main.pdf").write_text("x")
        (folder / "diagram.pdf").write_text("x")

        paper_tasks.paper_clean(Config.load(root=repo))

        assert sorted(p.name for p in folder.iterdir()) == ["diagram.pdf", "main.tex"]

    def test_clean_tolerates_an_unbuilt_paper(self, repo, recorder: Recorder, papers) -> None:
        """Cleaning what was never built removes nothing and is still a success.

        What paper.mk bought with ``|| true``, and here it falls out of there being no tool
        to fail.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            papers: The paper-writing helper.
        """
        papers("main.tex")
        paper_tasks.paper_clean(Config.load(root=repo))
        assert recorder.calls == []
        assert (repo / "docs" / "paper" / "main.tex").is_file()


class TestJoss:
    """``joss``: a JOSS Markdown manuscript, through the journal's own inara image (#147)."""

    @pytest.fixture
    def manuscript(self, repo) -> Path:
        """Write ``docs/paper/paper.md`` and return the paper folder.

        Args:
            repo: The repository root.

        Returns:
            The paper folder.
        """
        folder = repo / "docs" / "paper"
        folder.mkdir(parents=True)
        (folder / "paper.md").write_text("---\ntitle: Demo\n---\n\n# Summary\n")
        return folder

    def test_runs_inara_over_the_manuscript(
        self, repo, manuscript: Path, recorder: Recorder, present: set[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The folder is mounted on /data and the manuscript is named relative to it.

        ``getuid`` is patched rather than read, so the asserted vector is the same on every
        platform the suite runs on -- including Windows, which has no ``getuid`` at all.

        Args:
            repo: The repository root.
            manuscript: The paper folder holding ``paper.md``.
            recorder: The uv recorder.
            present: The installed-tool set.
            monkeypatch: pytest's patcher.
        """
        present.add("docker")
        monkeypatch.setattr(paper_tasks.os, "getuid", lambda: 1000, raising=False)
        monkeypatch.setattr(paper_tasks.os, "getgid", lambda: 100, raising=False)

        state = runner.run(["joss"], Config.load(root=repo))

        assert state.results[0].status is Status.OK
        call = recorder.find("docker")
        assert call.flags == [
            "run",
            "--rm",
            "--volume",
            f"{manuscript}:/data",
            "--user",
            "1000:100",
            "--env",
            "JOURNAL=joss",
            paper_tasks.JOSS_IMAGE,
            "-o",
            "pdf",
            "paper.md",
        ]
        assert call.kwargs["cwd"] == manuscript

    def test_the_image_is_pinned(self) -> None:
        """A tag, never ``latest`` or a bare name: the image decides what the PDF looks like."""
        name, _, tag = paper_tasks.JOSS_IMAGE.partition(":")
        assert name == "openjournals/inara"
        assert re.fullmatch(r"\d+\.\d+\.\d+", tag)

    def test_no_user_flag_without_a_uid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Windows has no ``getuid``, so the flag is omitted rather than invented.

        Args:
            monkeypatch: pytest's patcher.
        """
        monkeypatch.delattr(paper_tasks.os, "getuid", raising=False)
        assert paper_tasks.user_flags() == []

    def test_skips_without_docker(self, repo, manuscript: Path, recorder: Recorder, present: set[str]) -> None:
        """No docker on the machine is a skip, not a failure -- and runs nothing.

        Args:
            repo: The repository root.
            manuscript: The paper folder holding ``paper.md``.
            recorder: The uv recorder.
            present: The installed-tool set, left empty.
        """
        state = runner.run(["joss"], Config.load(root=repo))
        assert state.results[0].status is Status.SKIPPED
        assert "docker not found" in state.results[0].detail
        assert recorder.calls == []

    def test_skips_a_latex_only_paper_folder(self, repo, recorder: Recorder, present: set[str]) -> None:
        """A folder holding only ``.tex`` is ``paper``'s, and ``joss`` leaves it alone.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("docker")
        folder = repo / "docs" / "paper"
        folder.mkdir(parents=True)
        (folder / "main.tex").write_text("\\documentclass{article}\n")
        state = runner.run(["joss"], Config.load(root=repo))
        assert state.results[0].status is Status.SKIPPED
        assert "paper.md" in state.results[0].detail
        assert recorder.calls == []

    def test_clean_removes_the_draft_and_nothing_else(
        self, repo, manuscript: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``paper-clean`` undoes ``joss`` as it undoes ``paper`` (#389).

        Args:
            repo: The repository root.
            manuscript: The paper folder holding ``paper.md``.
            capsys: pytest's output capture.
        """
        for name in ("paper.pdf", "paper.bib", "figure.pdf"):
            (manuscript / name).write_text("x")
        paper_tasks.paper_clean(Config.load(root=repo))
        assert sorted(p.name for p in manuscript.iterdir()) == ["figure.pdf", "paper.bib", "paper.md"]
        assert "(1 file(s))" in capsys.readouterr().out

    def test_listed_only_where_a_manuscript_exists(self, cfg: Config) -> None:
        """A paper folder alone does not list ``joss``; a ``paper.md`` in it does.

        Args:
            cfg: A config resolved against a repository with no paper.
        """
        applies = REGISTRY["joss"].applies
        assert applies is not None
        assert not applies(cfg)
        folder = cfg.root / cfg.paper_folder
        folder.mkdir(parents=True)
        assert not applies(cfg)
        (folder / "paper.md").write_text("# Summary\n")
        assert applies(cfg)
