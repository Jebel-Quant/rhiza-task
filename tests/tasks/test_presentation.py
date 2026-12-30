"""The tasks in ``rhiza_task.tasks.presentation``."""

from __future__ import annotations

import re

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import Skip
from rhiza_task.tasks import presentation as presentation_tasks

from ..conftest import Recorder


class TestPresentation:
    """presentation.mk, minus the global npm install."""

    @pytest.fixture
    def deck(self, repo) -> None:
        """Write the default slide deck.

        Args:
            repo: The repository root.
        """
        (repo / "PRESENTATION.md").write_text("# Slide\n")

    def test_marp_on_path_wins(self, cfg: Config, present: set[str]) -> None:
        """A deliberately installed or pinned Marp is used as-is.

        Args:
            cfg: The resolved config.
            present: The installed-tool set.
        """
        present.update({"marp", "npx"})
        assert presentation_tasks.marp_argv(cfg) == ("marp", ())

    def test_npx_replaces_the_global_install(self, cfg: Config, present: set[str]) -> None:
        """``npx --yes`` keeps the fragment's convenience without the global install.

        Args:
            cfg: The resolved config.
            present: The installed-tool set.
        """
        present.add("npx")
        assert presentation_tasks.marp_argv(cfg) == ("npx", ("--yes", "@marp-team/marp-cli"))

    def test_marp_package_is_pinnable(self, repo, present: set[str]) -> None:
        """The setting is what npx is handed, so a consumer can pin the CLI.

        Args:
            repo: The throwaway repository.
            present: The installed-tool set.
        """
        present.add("npx")
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
            '[tool.rhiza-task]\nmarp-package = "@marp-team/marp-cli@4.2.3"\n'
        )
        _, prefix = presentation_tasks.marp_argv(Config.load(root=repo))
        assert prefix == ("--yes", "@marp-team/marp-cli@4.2.3")

    def test_no_node_at_all_skips(self, cfg: Config, present: set[str]) -> None:
        """Neither marp nor npx is a skip naming Node, which is the actual prerequisite.

        Args:
            cfg: The resolved config.
            present: The installed-tool set, left empty.
        """
        with pytest.raises(Skip, match=re.escape("nodejs.org")):
            presentation_tasks.marp_argv(cfg)

    def test_html_output_keeps_the_fragments_filename(
        self, repo, recorder: Recorder, present: set[str], deck: None
    ) -> None:
        """PRESENTATION.md still produces presentation.html, lower-cased.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
            deck: Writes the deck.
        """
        present.add("marp")
        state = runner.run(["presentation"], Config.load(root=repo))
        assert state.results[0].status is Status.OK
        assert recorder.find("marp").flags == ["--no-stdin", "PRESENTATION.md", "-o", "presentation.html"]

    def test_pdf_allows_local_files(self, repo, recorder: Recorder, present: set[str], deck: None) -> None:
        """Without the flag, headless Chrome drops every local image from the PDF.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
            deck: Writes the deck.
        """
        present.add("marp")
        presentation_tasks.presentation_pdf(Config.load(root=repo))
        flags = recorder.find("marp").flags
        assert flags == ["--no-stdin", "PRESENTATION.md", "-o", "presentation.pdf", "--allow-local-files"]

    def test_a_deck_in_a_subfolder_keeps_its_folder(self, repo, recorder: Recorder, present: set[str]) -> None:
        """Marp runs at the root, so it needs the whole path, and writes beside the source (#343).

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("marp")
        (repo / "Slides").mkdir()
        (repo / "Slides" / "Talk.md").write_text("# Slide\n")
        cfg = Config.load(root=repo, presentation_file="Slides/Talk.md")
        presentation_tasks.presentation(cfg)
        presentation_tasks.presentation_pdf(cfg)
        assert [call.flags for call in recorder.calls] == [
            ["--no-stdin", "Slides/Talk.md", "-o", "Slides/talk.html"],
            ["--no-stdin", "Slides/Talk.md", "-o", "Slides/talk.pdf", "--allow-local-files"],
        ]

    def test_missing_deck_skips(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """No PRESENTATION.md is a skip, not a Marp error.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("marp")
        with pytest.raises(Skip, match=re.escape("PRESENTATION.md")):
            presentation_tasks.presentation(cfg)
        assert recorder.calls == []

    def test_serve_watches_the_repository(self, repo, recorder: Recorder, present: set[str], deck: None) -> None:
        """``marp -s .``, unchanged.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            present: The installed-tool set.
            deck: Writes the deck.
        """
        present.add("marp")
        presentation_tasks.presentation_serve(Config.load(root=repo))
        assert recorder.find("marp").flags == ["-s", "."]
