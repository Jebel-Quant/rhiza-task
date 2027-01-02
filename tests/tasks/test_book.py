"""The tasks in ``rhiza_task.tasks.book``."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip, lookup
from rhiza_task.tasks import book as book_tasks

from ..conftest import Recorder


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

    def test_a_warning_fails_the_build_only_when_asked_to(self, cfg: Config, recorder: Recorder) -> None:
        """Zensical reports a dead link as a warning, and ``--strict`` is what makes it fail.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
        for strict in (False, True):
            recorder.calls.clear()
            book_tasks.book(replace(cfg, book_strict=strict))
            assert ("--strict" in recorder.find(f"zensical{cfg.zensical_version}").flags) is strict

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


class TestMarimo:
    """marimo.mk's two targets."""

    def test_validate_skips_an_empty_folder(self, cfg: Config, recorder: Recorder) -> None:
        """A notebook folder with no notebooks is a skip.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg.path("marimo_folder").mkdir(parents=True)
        with pytest.raises(Skip, match="no notebooks"):
            book_tasks.marimo_validate(cfg)

    def test_validate_reports_every_failure_not_just_the_first(self, cfg: Config, recorder: Recorder) -> None:
        """Two broken notebooks are both named, and each gets its artefact folder.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        (folder / "one.py").write_text("")
        (folder / "two.py").write_text("")
        recorder.codes = [1, 1]
        with pytest.raises(Failed, match="2 notebook"):
            book_tasks.marimo_validate(cfg)
        assert (cfg.root / "results" / "one").is_dir()
        assert (cfg.root / "results" / "two").is_dir()

    def test_validate_passes_when_every_notebook_runs(self, cfg: Config, recorder: Recorder) -> None:
        """A clean run reports the count.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        (folder / "one.py").write_text("")
        book_tasks.marimo_validate(cfg)

    def test_validate_runs_each_notebook_from_its_own_header(self, cfg: Config, recorder: Recorder) -> None:
        """``uv run --script <notebook>``, so the PEP 723 header decides the environment (#310).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        notebook = folder / "one.py"
        notebook.write_text("")
        book_tasks.marimo_validate(cfg)
        call = recorder.find(str(notebook))
        assert call.kwargs["uv_args"] == ("--script",)
        assert call.kwargs["env"] == {"NOTEBOOK_OUTPUT_FOLDER": str(cfg.root / "results" / "one")}

    def test_editor_runs_in_the_notebook_folder(self, cfg: Config, recorder: Recorder) -> None:
        """The editor is started with the notebook folder as its working directory.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg.path("marimo_folder").mkdir(parents=True)
        book_tasks.marimo(cfg)
        call = recorder.find("marimo")
        assert call.kwargs["cwd"] == cfg.path("marimo_folder")
        assert call.kwargs["no_project"] is True


class TestBookHelpers:
    """book.mk's two internal steps."""

    def test_reports_are_copied_into_the_docs_tree(self, cfg: Config, recorder: Recorder) -> None:
        """``_tests`` output becomes ``docs/reports``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "_tests" / "html-report").mkdir(parents=True)
        (cfg.root / "_tests" / "html-report" / "report.html").write_text("<html/>")
        book_tasks._copy_reports(cfg)
        assert (cfg.root / "docs" / "reports" / "html-report" / "report.html").is_file()

    def test_a_report_that_is_gone_leaves_the_docs_tree(self, cfg: Config) -> None:
        """What an earlier book copied is removed; a page somebody wrote is not (#372).

        Args:
            cfg: The resolved config.
        """
        reports, published = cfg.root / "_tests", cfg.root / "docs" / "reports"
        (reports / "html-coverage").mkdir(parents=True)
        (reports / "html-coverage" / "deleted_module.html").write_text("<html/>")
        (reports / "junit.xml").write_text("<testsuites/>")
        published.mkdir(parents=True)
        (published / "annual.md").write_text("# Written by hand\n")
        book_tasks._copy_reports(cfg)
        (reports / "html-coverage" / "deleted_module.html").unlink()
        book_tasks._copy_reports(cfg)
        assert not (published / "html-coverage" / "deleted_module.html").exists()
        assert (published / "junit.xml").is_file()
        assert (published / "annual.md").read_text() == "# Written by hand\n"

    def test_the_copied_reports_go_when_there_are_none_left(self, cfg: Config) -> None:
        """A run that produced no reports does not publish the previous run's.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "_tests").mkdir()
        (cfg.root / "_tests" / "junit.xml").write_text("<testsuites/>")
        book_tasks._copy_reports(cfg)
        (cfg.root / "_tests" / "junit.xml").unlink()
        book_tasks._copy_reports(cfg)
        assert list((cfg.root / "docs" / "reports").iterdir()) == []

    def test_the_list_of_copied_reports_cannot_reach_outside(self, cfg: Config) -> None:
        """An entry that points elsewhere, or at nothing, removes nothing.

        Args:
            cfg: The resolved config.
        """
        published = cfg.root / "docs" / "reports"
        published.mkdir(parents=True)
        (cfg.root / "docs" / "index.md").write_text("# Home\n")
        (published / book_tasks.COPIED_REPORTS).write_text("../index.md\nnever-there.html\n")
        book_tasks._copy_reports(cfg)
        assert (cfg.root / "docs" / "index.md").is_file()

    def test_reports_and_exports_follow_docs_folder(self, cfg: Config, recorder: Recorder) -> None:
        """A site built from another folder gets them too, and no stray ``docs`` appears (#372).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        other = Config.load(root=cfg.root, docs_folder="documentation", marimo_folder="notebooks")
        (cfg.root / "_tests").mkdir()
        (cfg.root / "_tests" / "junit.xml").write_text("<testsuites/>")
        (cfg.root / "notebooks").mkdir()
        (cfg.root / "notebooks" / "alpha.py").write_text("")
        book_tasks._copy_reports(other)
        book_tasks._export_notebooks(other)
        assert (cfg.root / "documentation" / "reports" / "junit.xml").is_file()
        assert recorder.find("marimo").flags[-1] == str(cfg.root / "documentation" / "notebooks" / "alpha.html")
        assert (cfg.root / "notebooks" / "alpha.py").is_file()
        assert not (cfg.root / "docs").exists()

    def test_empty_reports_are_tolerated(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No reports is a warning, not a failure: the book is still worth building.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        (cfg.root / "_tests").mkdir()
        book_tasks._copy_reports(cfg)
        assert "no _tests output" in capsys.readouterr().out

    def test_each_notebook_is_exported_to_html(self, cfg: Config, recorder: Recorder) -> None:
        """Export runs once per notebook, writing into ``docs/notebooks``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        (folder / "alpha.py").write_text("")
        (folder / "beta.py").write_text("")
        book_tasks._export_notebooks(cfg)
        exports = [c for c in recorder.calls if c.tool == "marimo"]
        # A set, because the exports run at the same time and may be recorded in either order.
        assert {Path(call.flags[-1]) for call in exports} == {
            cfg.root / "docs" / "notebooks" / "alpha.html",
            cfg.root / "docs" / "notebooks" / "beta.html",
        }
        assert all(call.kwargs["grouped"] is True for call in exports)

    def test_the_export_of_a_deleted_notebook_leaves_the_docs_tree(self, cfg: Config, recorder: Recorder) -> None:
        """What an earlier book exported is removed; a page somebody added is not (#416).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which writes no file, so the exports are made here.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        for name in ("one", "two"):
            (folder / f"{name}.py").write_text("")
        book_tasks._export_notebooks(cfg)
        published = cfg.root / "docs" / "notebooks"
        for name in ("one", "two", "by-hand"):
            (published / f"{name}.html").write_text("<html/>")
        (folder / "two.py").unlink()
        book_tasks._export_notebooks(cfg)
        assert not (published / "two.html").exists()
        assert (published / "by-hand.html").is_file()
        assert (published / book_tasks.EXPORTED_NOTEBOOKS).read_text() == "one.html\n"

    def test_the_exports_go_with_the_notebook_folder(self, cfg: Config) -> None:
        """Without a notebook folder nothing is exported, and nothing old is published either (#416).

        Args:
            cfg: The resolved config.
        """
        other = Config.load(root=cfg.root, marimo_folder="gone")
        published = cfg.root / "docs" / "notebooks"
        published.mkdir(parents=True)
        (published / "one.html").write_text("<html/>")
        (published / book_tasks.EXPORTED_NOTEBOOKS).write_text("one.html\n")
        book_tasks._export_notebooks(other)
        assert list(published.iterdir()) == []

    def test_notebooks_are_exported_at_the_same_time(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two exports overlap: each waits for the other, which a plain loop never satisfies.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        (folder / "alpha.py").write_text("")
        (folder / "beta.py").write_text("")
        meeting = threading.Barrier(2, timeout=10)
        monkeypatch.setattr(book_tasks.os, "cpu_count", lambda: 2)
        monkeypatch.setattr(book_tasks, "uv_run", lambda *args, **kwargs: meeting.wait())
        book_tasks._export_notebooks(cfg)
        assert not meeting.broken

    def test_a_failing_notebook_fails_the_export(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A failure in a worker thread reaches the task instead of being swallowed.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        folder = cfg.path("marimo_folder")
        folder.mkdir(parents=True)
        (folder / "alpha.py").write_text("")
        (folder / "beta.py").write_text("")

        def fail_beta(*args: str, **kwargs: object) -> int:
            """Fail for one notebook only.

            Args:
                *args: The marimo arguments.
                **kwargs: Ignored.

            Returns:
                Zero for the other notebook.

            Raises:
                Failed: For ``beta.py``.
            """
            if "beta.py" in args:
                raise Failed(1, "marimo failed")
            return 0

        monkeypatch.setattr(book_tasks, "uv_run", fail_beta)
        with pytest.raises(Failed, match="marimo failed"):
            book_tasks._export_notebooks(cfg)

    def test_serve_serves_the_built_output(self, cfg: Config, recorder: Recorder) -> None:
        """The HTTP server runs inside the book output folder.

        Python's own server rather than an editor's, because the JetBrains one refuses to
        serve gitignored directories and ``_book`` is one.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg.path("book_output").mkdir()
        book_tasks.serve(cfg)
        call = recorder.find("python")
        assert call.flags == ["-m", "http.server", "8000", "--bind", "127.0.0.1"]
        assert call.kwargs["cwd"] == cfg.path("book_output")

    def test_serve_skips_when_there_is_no_book(self, cfg: Config, recorder: Recorder) -> None:
        """``book`` may have skipped, and a server in a missing folder is a traceback (#375).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="no built book at '_book'"):
            book_tasks.serve(cfg)
        assert recorder.calls == []


@pytest.mark.parametrize(
    ("status", "warned"),
    [(0, False), (3, True)],
)
def test_a_failed_badge_is_reported_and_the_book_kept(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int, warned: bool
) -> None:
    """The badge is not worth failing a book for, but its absence is worth a line.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
        status: What genbadge exits with.
        warned: Whether a warning is expected.
    """
    (cfg.root / "mkdocs.yml").write_text("site_name: demo\n")
    (cfg.root / "_tests").mkdir()
    (cfg.root / "_tests" / "coverage.xml").write_text("<coverage/>")

    def fake_uvx(name: str, *_args: str, **kwargs: object) -> int:
        """Build a one-page site, or fail as genbadge.

        Args:
            name: The tool.
            *_args: Its arguments.
            **kwargs: The keyword arguments.

        Returns:
            The exit status.
        """
        if name.startswith("genbadge"):
            assert kwargs["check"] is False
            return status
        cfg.path("book_output").mkdir()
        (cfg.path("book_output") / "index.html").write_text("home")
        return 0

    monkeypatch.setattr(book_tasks, "uvx", fake_uvx)
    book_tasks.book(cfg)
    out = capsys.readouterr().out
    assert ("genbadge exited 3; the book has no coverage badge" in out) is warned
    assert "[SUCCESS]" in out


def test_only_text_reports_are_scrubbed(tmp_path: Path) -> None:
    """A file with another suffix is left alone, even when it holds the path.

    Args:
        tmp_path: The repository root and the published copy.
    """
    for name in ("page.html", "data.bin"):
        (tmp_path / name).write_text(f"{tmp_path}/src")
    book_tasks._scrub_local_paths(tmp_path, tmp_path)
    assert (tmp_path / "page.html").read_text() == "./src"
    assert (tmp_path / "data.bin").read_text() == f"{tmp_path}/src"


def test_notebooks_are_exported_into_a_docs_folder_that_is_not_there(tmp_path: Path, recorder: Recorder) -> None:
    """A project can keep its notebooks elsewhere and have no other page.

    Args:
        tmp_path: pytest's temporary directory.
        recorder: Records what would have run.
    """
    (tmp_path / "nb").mkdir()
    (tmp_path / "nb" / "demo.py").write_text("import marimo\n", encoding="utf-8")
    book_tasks._export_notebooks(Config.load(root=tmp_path, marimo_folder="nb"))
    assert recorder.calls
    assert (tmp_path / "docs" / "notebooks").is_dir()
