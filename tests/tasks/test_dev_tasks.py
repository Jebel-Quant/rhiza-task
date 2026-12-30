"""``doctor`` and ``clean``, plus the book and marimo bodies the recorder cannot reach."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import REGISTRY, Failed, Skip
from rhiza_task.tasks import book as book_tasks
from rhiza_task.tasks import doctor as doctor_module
from rhiza_task.tasks import quality
from rhiza_task.tasks import setup as setup_tasks

from ..conftest import Recorder


class TestDoctor:
    """doctor.mk's 69 lines of shell, as a task."""

    @pytest.fixture
    def tools(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
        """Pretend every tool is present, and let a test edit the versions.

        Args:
            monkeypatch: pytest's patcher.

        Returns:
            A mutable map of tool name to ``--version`` output.
        """
        versions = {
            "uv": "uv 0.9.2 (abc 2026-01-01)",
            "git": "git version 2.39.5",
        }
        monkeypatch.setattr(doctor_module.shutil, "which", lambda name: f"/fake/{name}" if name in versions else None)

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Return the canned ``--version`` output for the tool being probed.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Ignored; subprocess accepts many and this fake needs none.

            Returns:
                A completed process carrying the faked output.
            """
            name = Path(argv[0]).name
            return subprocess.CompletedProcess(argv, 0, stdout=versions.get(name, ""), stderr="")

        monkeypatch.setattr(doctor_module.subprocess, "run", fake_run)
        # A developer's own override would otherwise be what these tests look up.
        monkeypatch.delenv("RHIZA_UV_BIN", raising=False)
        return versions

    def test_passes_when_everything_is_current(
        self, cfg: Config, tools: dict[str, str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Every tool present and recent enough.

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
            capsys: pytest's output capture.
        """
        doctor_module.doctor(cfg)
        out = capsys.readouterr().out
        assert out.count("[ OK ]") == len(doctor_module.TOOLS)

    def test_fails_on_an_outdated_required_tool(self, cfg: Config, tools: dict[str, str]) -> None:
        """An old uv is a hard failure.

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
        """
        tools["uv"] = "uv 0.3.9"
        with pytest.raises(Failed, match="uv"):
            doctor_module.doctor(cfg)

    def test_a_tool_that_cannot_be_started_is_reported_with_the_rest(
        self, cfg: Config, tools: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The diagnostic goes on to the next tool, and says why this one is no use (#491).

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        answer = doctor_module.subprocess.run

        def refuse_uv(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Answer for every tool but uv.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Passed on.

            Returns:
                The faked output.

            Raises:
                PermissionError: For uv.
            """
            if argv[0].endswith("uv"):
                raise PermissionError(13, "Permission denied", argv[0])
            return answer(argv, **kwargs)

        monkeypatch.setattr(doctor_module.subprocess, "run", refuse_uv)
        with pytest.raises(Failed, match=r"^missing, broken or outdated: uv$"):
            doctor_module.doctor(cfg)
        out = capsys.readouterr().out
        assert "Permission denied: '/fake/uv'" in out
        assert out.count("[ OK ]") == len(tools) - 1

    def test_probes_nothing_a_guard_already_owns(self) -> None:
        """The diagnostic and the guards partition the question; they must not overlap.

        ``doctor`` answers "can this machine run the CLI at all", so it names uv and git and
        fails on a miss. Every other binary the package reaches for -- docker, gh, git-lfs,
        tectonic, marp -- is a precondition on the one task that wraps it, and reports itself
        on that task's ``skipped`` line with an install URL in its ``reason``. Listing one of
        them here too would answer the same question one indirection further from where it
        matters, and would need updating whenever a bundle gained a tool.

        The assertion is disjointness rather than a transcribed list, so a new guard tool
        needs no edit here and a *duplicated* one fails.
        """
        named = {tool.name for tool in doctor_module.TOOLS}
        guarded = {guard.tool for spec in REGISTRY.values() for guard in spec.guards if guard.tool}
        assert guarded, "no task guards on a tool; this test would pass vacuously"
        assert named.isdisjoint(guarded)

    def test_probing_make_would_be_a_regression(self) -> None:
        """doctor.mk required GNU make, and this package has no make layer to require it for.

        Kept as its own case because it is the correction, not a corollary: make was carried
        over as an *optional* entry for the sake of a repo-owned Makefile forwarding to the
        CLI, warned about on every clean run, and no task in the registry needs it. A guard
        would not catch its return, since nothing guards on make either.
        """
        assert "make" not in {tool.name for tool in doctor_module.TOOLS}

    def test_fails_when_a_required_tool_is_absent(self, cfg: Config, tools: dict[str, str]) -> None:
        """A missing git is reported with its install URL and fails.

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
        """
        del tools["git"]
        with pytest.raises(Failed, match="git"):
            doctor_module.doctor(cfg)

    def test_checks_the_uv_the_tasks_would_run(
        self, cfg: Config, tools: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``RHIZA_UV_BIN`` is asked, not PATH, whether or not PATH has a uv as well (#426).

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setenv("RHIZA_UV_BIN", "pinned-uv")
        with pytest.raises(Failed, match="uv"):
            doctor_module.doctor(cfg)
        assert "RHIZA_UV_BIN=pinned-uv is not an executable" in capsys.readouterr().out
        tools["pinned-uv"] = "uv 0.10.0"
        doctor_module.doctor(cfg)
        assert "0.10.0" in capsys.readouterr().out

    def test_unparseable_version_fails_rather_than_passing(self, cfg: Config, tools: dict[str, str]) -> None:
        """A tool that prints no version is not assumed to be fine.

        Args:
            cfg: The resolved config.
            tools: The faked tool versions.
        """
        tools["uv"] = "some other output entirely"
        with pytest.raises(Failed, match="uv"):
            doctor_module.doctor(cfg)


class TestClean:
    """bootstrap.mk's ``clean``."""

    @pytest.fixture
    def git_spy(self, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
        """Record git invocations and fake a branch listing with one deletable branch.

        Args:
            monkeypatch: pytest's patcher.

        Returns:
            The recorded argument vectors.
        """
        seen: list[list[str]] = []
        listing = (
            "main\t\t/repo\n"
            "merged-branch\t[gone]\t\n"
            "worktree-br\t[gone]\t/elsewhere\n"
            "ahead-branch\t[ahead 1]\t\n"
            "never-pushed\t\t\n"
        )

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Record the git invocation and answer a branch listing when asked for one.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Ignored.

            Returns:
                A completed process, carrying the listing only for ``for-each-ref``.
            """
            seen.append(argv[1:])
            out = listing if argv[1] == "for-each-ref" else ""
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

        monkeypatch.setattr(quality.subprocess, "run", fake_run)
        return seen

    def test_without_git_nothing_is_deleted(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Git decides what is an artifact, so its absence is a failure and not a guess (#400).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        (cfg.root / "dist").mkdir()
        monkeypatch.setattr(quality.shutil, "which", lambda _name: None)
        with pytest.raises(Failed, match="git not found"):
            quality.clean(cfg)
        assert (cfg.root / "dist").is_dir()

    @pytest.mark.parametrize(
        ("stderr", "reason"),
        [("fatal: detected dubious ownership in repository\nTo add an exception", "dubious ownership"), ("", "no")],
    )
    def test_a_git_that_cannot_answer_deletes_nothing(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, stderr: str, reason: str
    ) -> None:
        """Its empty output read as "not tracked", and a committed ``dist/`` was deleted (#409).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            stderr: What git prints.
            reason: The part of it the failure repeats.
        """
        seen: list[str] = []

        def refuse(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Fail every command the way git does in somebody else's checkout.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Ignored.

            Returns:
                A completed process with git's status for a fatal error.
            """
            seen.append(argv[1])
            return subprocess.CompletedProcess(argv, 128, stdout="", stderr=stderr)

        (cfg.root / "dist").mkdir()
        monkeypatch.setattr(quality.subprocess, "run", refuse)
        with pytest.raises(Failed, match=f"git ls-files failed: .*{reason}") as excinfo:
            quality.clean(cfg)
        assert excinfo.value.code == 128
        assert seen == ["ls-files"]
        assert (cfg.root / "dist").is_dir()

    def test_removes_artifacts_but_keeps_env_files(self, cfg: Config, git_spy: list[list[str]]) -> None:
        """Build output goes; ``.env`` stays.

        A ``.env`` holds local configuration that is expensive to reconstruct and is not an
        artifact, which is why the git-clean call excludes it.

        Args:
            cfg: The resolved config.
            git_spy: The git recorder.
        """
        (cfg.root / "dist").mkdir()
        (cfg.root / "demo.egg-info").mkdir()
        (cfg.root / ".coverage").write_text("data")
        quality.clean(cfg)
        assert not (cfg.root / "dist").exists()
        assert not (cfg.root / "demo.egg-info").exists()
        assert not (cfg.root / ".coverage").exists()
        clean_call = next(c for c in git_spy if c[0] == "clean")
        assert "!.env" in clean_call

    def test_removes_a_custom_book_output(self, cfg: Config, git_spy: list[list[str]]) -> None:
        """The configured folder goes, not only the default name (#352).

        Args:
            cfg: The resolved config.
            git_spy: The git recorder, which reports no tracked file.
        """
        (cfg.root / "build-site" / "html").mkdir(parents=True)
        quality.clean(Config.load(root=cfg.root, book_output="build-site/html"))
        assert not (cfg.root / "build-site" / "html").exists()
        assert ["ls-files", "--", "build-site/html"] in git_spy

    def test_keeps_a_custom_book_output_that_is_tracked(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A committed site is not an artifact, and the run says why it stayed.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Answer ``ls-files`` with one tracked file, and everything else with nothing.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Ignored.

            Returns:
                A completed process.
            """
            return subprocess.CompletedProcess(argv, 0, stdout="site/a.html\n" if argv[1] == "ls-files" else "")

        monkeypatch.setattr(quality.subprocess, "run", fake_run)
        (cfg.root / "site").mkdir()
        quality.clean(Config.load(root=cfg.root, book_output="site"))
        assert (cfg.root / "site").is_dir()
        assert "keeping site: git tracks it, or files in it" in capsys.readouterr().out

    @pytest.mark.parametrize("name", ["build", "dist", "_book", "demo.egg-info"])
    def test_keeps_any_artifact_folder_git_tracks(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
    ) -> None:
        """A committed ``build/`` stays, with its uncommitted edits, and the rest still goes (#358).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
            name: The folder the repository tracks.
        """

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Answer ``ls-files`` with a tracked file for the one folder that has any.

            Args:
                argv: The argument vector, executable first.
                **kwargs: Ignored.

            Returns:
                A completed process.
            """
            tracked = argv[1:] == ["ls-files", "--", name]
            return subprocess.CompletedProcess(argv, 0, stdout=f"{name}/Dockerfile\n" if tracked else "")

        monkeypatch.setattr(quality.subprocess, "run", fake_run)
        for folder in (name, "_tests"):
            (cfg.root / folder).mkdir()
            (cfg.root / folder / "Dockerfile").write_text("FROM scratch\n")
        quality.clean(cfg)
        assert (cfg.root / name / "Dockerfile").read_text() == "FROM scratch\n"
        assert not (cfg.root / "_tests").exists()
        assert f"keeping {name}:" in capsys.readouterr().out

    def test_todos_skips_a_custom_book_output(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """A copy of a comment in the built site is not a second TODO (#352).

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        for folder in ("site", "notes"):
            (cfg.root / folder).mkdir()
            (cfg.root / folder / "page.md").write_text("TODO" + ": write this\n")
        quality.todos(Config.load(root=cfg.root, book_output="site"))
        out = capsys.readouterr().out
        assert "notes/page.md:1" in out
        assert "site/page.md" not in out

    def test_todos_lists_a_marker_that_names_somebody(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """Go writes ``TODO(name):``, which counts; a word without a colon still does not (#418).

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        lines = ("// TODO" + "(alice): b", "// FIXME" + "(#12): d", "// HACK" + ": e", "// TODO" + " c")
        (cfg.root / "main.go").write_text("\n".join(lines) + "\n")
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "[INFO] 3 item(s) found." in out
        assert "main.go:4" not in out

    def test_todos_leaves_out_cargo_s_target_folder(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """The packaged copy of a crate is not a second TODO, and another ``target`` still counts (#376).

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        for folder in ("src", "target/package/demo-0.1.0/src", "docs/target"):
            (cfg.root / folder).mkdir(parents=True, exist_ok=True)
            (cfg.root / folder / "lib.rs").write_text("// TODO" + ": once\n")
        (cfg.root / "target" / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "docs/target/lib.rs:1" in out
        assert "src/lib.rs:1" in out
        assert "target/package" not in out
        assert "[INFO] 2 item(s) found." in out

    def test_todos_does_not_follow_links(self, cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
        """A link to a parent folder, or to a file, does not repeat a TODO (#362).

        One folder link rather than two, so that the bug coming back fails this test instead of
        hanging it.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        notes = cfg.root / "notes"
        notes.mkdir()
        (notes / "page.md").write_text("TODO" + ": write this\n")
        try:
            (notes / "up").symlink_to(cfg.root, target_is_directory=True)
            (notes / "copy.md").symlink_to(notes / "page.md")
        except OSError:  # Windows without the right to create links.
            pytest.skip("this machine cannot create symlinks")
        quality.todos(cfg)
        assert capsys.readouterr().out == "notes/page.md:1: TODO" + ": write this\n\n[INFO] 1 item(s) found.\n"

    def test_deletes_only_deletable_gone_branches(self, cfg: Config, git_spy: list[list[str]]) -> None:
        """A branch whose remote is gone is deleted -- unless it is checked out.

        A worktree path means current or checked out elsewhere; git refuses to delete
        either, which is how the make recipe's ``xargs`` used to fail. A branch ahead of its
        upstream, or with none, holds work that exists nowhere else and is kept.

        Args:
            cfg: The resolved config.
            git_spy: The git recorder.
        """
        quality.clean(cfg)
        deleted = [c[2] for c in git_spy if c[:2] == ["branch", "-D"]]
        assert deleted == ["merged-branch"]

    def test_git_output_is_decoded_as_utf_8(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Git writes UTF-8 whatever the locale, and a branch name may need it (#363).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        decoding: set[tuple[object, object]] = set()

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Record how the output is to be decoded.

            Args:
                argv: The argument vector, executable first.
                **kwargs: The keyword arguments.

            Returns:
                A completed process that printed nothing.
            """
            decoding.add((kwargs.get("encoding"), kwargs.get("errors")))
            return subprocess.CompletedProcess(argv, 0, stdout="")

        monkeypatch.setattr(quality.subprocess, "run", fake_run)
        quality.clean(cfg)
        assert decoding == {("utf-8", "replace")}

    def test_never_asks_git_for_a_commit_subject(self, cfg: Config, git_spy: list[list[str]]) -> None:
        """No free text reaches the decision, so a subject cannot mark a branch as gone (#325).

        ``git branch -vv`` ends each line in the subject, and one quoting ``[origin/x: gone]``
        got a never-pushed branch force-deleted. ``ci.yml`` asks real git the same question.

        Args:
            cfg: The resolved config.
            git_spy: The git recorder.
        """
        quality.clean(cfg)
        assert ["for-each-ref", f"--format={quality.BRANCH_FIELDS}", "refs/heads"] in git_spy
        assert not any(c[:2] == ["branch", "-vv"] for c in git_spy)
        assert "subject" not in quality.BRANCH_FIELDS
        assert "contents" not in quality.BRANCH_FIELDS


class TestSemgrep:
    """quality.mk's ``semgrep``."""

    def test_skips_without_a_rule_file(self, cfg: Config, recorder: Recorder) -> None:
        """No rules, nothing to run.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match=r"semgrep\.yml"):
            quality.semgrep(cfg)

    def test_runs_against_the_source_folder(self, cfg: Config, recorder: Recorder) -> None:
        """The rule file is passed by absolute path, the target by the configured name.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".rhiza").mkdir()
        (cfg.root / ".rhiza" / "semgrep.yml").write_text("rules: []\n")
        quality.semgrep(cfg)
        assert recorder.find("semgrep").flags[-1] == "src"

    def test_fails_on_findings(self, cfg: Config, recorder: Recorder) -> None:
        """``--error`` is passed, because semgrep exits 0 on findings without it (#231).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".rhiza").mkdir()
        (cfg.root / ".rhiza" / "semgrep.yml").write_text("rules: []\n")
        quality.semgrep(cfg)
        assert "--error" in recorder.find("semgrep").flags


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


class TestHookInstall:
    """The conditional pre-commit hook install every ``install`` recipe carries."""

    def _stub_git(
        self,
        monkeypatch: pytest.MonkeyPatch,
        hooks_path: str = "",
        git_path: str = ".git/hooks/pre-commit",
    ) -> None:
        """Answer the two git queries ``install_hooks`` makes, by argument rather than blindly.

        One canned string for every call would conflate them: ``core.hooksPath`` reporting
        the hook's own path would skip the install, and the checks below would then pass
        while asserting nothing.

        Args:
            monkeypatch: pytest's patcher.
            hooks_path: What ``config --get core.hooksPath`` reports.
            git_path: What ``rev-parse --git-path`` reports.
        """

        def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Stand in for git, dispatching on the subcommand.

            Args:
                argv: The argument vector, git first.
                **kwargs: Ignored; the real call passes ``cwd``, ``text`` and friends.

            Returns:
                A successful result carrying the answer for that subcommand.
            """
            answer = hooks_path if "config" in argv else git_path
            return subprocess.CompletedProcess(argv, 0, stdout=f"{answer}\n", stderr="")

        monkeypatch.setattr(quality.subprocess, "run", run)

    def _write_hook(self, cfg: Config, name: str, body: str) -> Path:
        """Write a git hook into the throwaway repository.

        Args:
            cfg: The resolved config.
            name: The file name under ``.git/hooks``.
            body: Its content.

        Returns:
            The path written.
        """
        hooks = cfg.root / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        path = hooks / name
        path.write_text(body)
        return path

    PRE_COMMIT_HOOK = "#!/usr/bin/env bash\n# File generated by pre-commit: https://pre-commit.com\n"
    """What pre-commit 4.4.0 writes, header included -- the string the check keys on."""

    PREK_HOOK = "#!/bin/sh\n# File generated by prek: https://github.com/j178/prek\n"
    """prek's own shim, which must *not* be forced over: doing so would print an
    ``Overwriting existing hook`` line on every gate a consumer runs."""

    def test_without_git_the_install_goes_on(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``install`` is a prerequisite of nearly every gate, and a slim image has no git (#400).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        (cfg.root / ".pre-commit-config.yaml").touch()
        monkeypatch.setattr(quality.shutil, "which", lambda _name: None)
        quality.install_hooks(cfg)
        assert recorder.calls == []
        assert "git not found" in capsys.readouterr().out

    def test_forces_over_pre_commit_s_own_hook(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The 0.x upgrade: a classic hook in place means migration mode, which breaks commits.

        Without ``-f`` prek moves the hook to ``pre-commit.legacy`` and runs it too, and
        pre-commit's generated script refuses to run in that state -- so ``git commit``
        fails, pointing the reader at pre-commit's issue tracker. See #171.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._stub_git(monkeypatch)
        self._write_hook(cfg, "pre-commit", self.PRE_COMMIT_HOOK)
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert recorder.find("prek").flags == ["install", "-f", "-c", ".pre-commit-config.yaml"]
        assert "pre-commit" in capsys.readouterr().out

    def test_forces_when_only_the_legacy_file_is_left(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The state is sticky, and this is the half that makes it so.

        Once ``pre-commit.legacy`` exists, prek's shim is the live hook and every later
        ``install`` re-enters migration mode -- so a consumer running ``test`` again cannot
        heal it, and the gate reaffirms the broken commit path each time.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        self._stub_git(monkeypatch)
        self._write_hook(cfg, "pre-commit", self.PREK_HOOK)
        self._write_hook(cfg, "pre-commit.legacy", self.PRE_COMMIT_HOOK)
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert "-f" in recorder.find("prek").flags

    def test_leaves_prek_s_own_shim_alone(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nothing to clear is nothing to force, so the common case stays quiet.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        self._stub_git(monkeypatch)
        self._write_hook(cfg, "pre-commit", self.PREK_HOOK)
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert "-f" not in recorder.find("prek").flags

    @pytest.mark.parametrize("name", ["pre-commit", "pre-commit.legacy"])
    def test_never_forces_over_a_hand_written_hook(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """The cost of forcing unconditionally, and why the condition is the file.

        A developer's own hook is not covered by ``core.hooksPath``, and ``install`` runs on
        nearly every gate -- so a blanket ``-f`` would delete it on the next ``test`` for one
        line of output. Both stages are parametrised because migration mode moves such a
        hook to ``.legacy``, and a rule keyed on that file's mere *existence* would delete it
        one run later instead.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            name: Which of the two locations holds the hand-written hook.
        """
        self._stub_git(monkeypatch)
        self._write_hook(cfg, name, "#!/bin/sh\nmake lint\n")
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert "-f" not in recorder.find("prek").flags

    def test_asks_git_where_the_hooks_live(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A worktree or submodule keeps its hooks under the parent's git directory.

        ``root/.git/hooks`` would find nothing there and report no legacy hook, which is the
        wrong answer in the direction that stays silent -- so the location comes from
        ``git rev-parse --git-path``, absolute answer included.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            tmp_path: Somewhere outside the repository to put the real git directory.
        """
        elsewhere = tmp_path / "parent" / "modules" / "demo" / "hooks"
        elsewhere.mkdir(parents=True)
        (elsewhere / "pre-commit").write_text(self.PRE_COMMIT_HOOK)
        self._stub_git(monkeypatch, git_path=str(elsewhere / "pre-commit"))
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert "-f" in recorder.find("prek").flags

    def test_skipped_when_an_external_manager_owns_hookspath(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No install is attempted when ``core.hooksPath`` is set, because prek refuses.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(
            quality.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess([], 0, stdout=".husky\n", stderr=""),
        )
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert "core.hooksPath" in capsys.readouterr().out
        assert "prek" not in recorder.tools()

    def test_installs_with_an_explicit_config(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``-c`` is repeated here as well as in ``fmt``, and for the same reason.

        prek bakes the flag into the generated shim, so omitting it here would let the
        commit-time gate rediscover nested projects and stop meaning what ``fmt`` means.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(
            quality.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        )
        (cfg.root / ".pre-commit-config.yaml").touch()
        quality.install_hooks(cfg)
        assert recorder.find("prek").flags == ["install", "-c", ".pre-commit-config.yaml"]
        assert recorder.find("prek").kwargs["check"] is False


class TestSetupHook:
    """The repo-owned environment hook, and the reason it hangs off ``install``."""

    def _write(self, cfg: Config, *, executable: bool) -> Path:
        """Write a hook into the throwaway repository.

        Args:
            cfg: The resolved config.
            executable: Whether to set the execute bit.

        Returns:
            The hook's path.
        """
        hook = cfg.root / setup_tasks.HOOK
        hook.write_text("#!/usr/bin/env bash\napt-get install -y graphviz\n")
        hook.chmod(0o755 if executable else 0o644)
        return hook

    @pytest.fixture
    def on_posix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Pin the POSIX branch, for the tests that are about something other than platform.

        The suite runs on ``windows-latest`` too, where the hook is handed to ``sh`` and the
        vector gains a leading interpreter -- a real difference, and one with its own two
        tests below. Everything else here asserts the *shape* of the invocation, so it pins
        the branch rather than accommodating both and asserting neither precisely.

        Args:
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(setup_tasks, "POSIX", True)

    def test_no_hook_succeeds_rather_than_skipping(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An absent hook is the absence of a request, so it is not a skip.

        Deliberately not ``Skip``: ``--strict`` promotes a skip to a failure so CI can assert
        a gate measured something, and most repositories need no native provisioning -- so
        skipping here would fail every ``--strict`` run on the common case. See
        ``test_strict_does_not_fail_a_repository_that_needs_no_provisioning``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        setup_tasks.setup(cfg)
        assert recorder.calls == []
        assert "nothing to provision" in capsys.readouterr().out

    def test_strict_does_not_fail_a_repository_that_needs_no_provisioning(
        self, cfg: Config, recorder: Recorder
    ) -> None:
        """The regression this asymmetry exists to prevent, asserted through the runner.

        ``--strict`` is what CI uses to demand that a gate did its work. If an absent hook
        skipped, every ``--strict`` invocation would fail on a repository that simply has no
        native dependencies -- and ``install`` would be reported ``blocked`` behind it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        state = run(["install"], Config.load(root=cfg.root, strict=True))
        assert [(r.name, r.status) for r in state.results] == [("setup", Status.OK), ("install", Status.OK)]
        assert not state.failed

    def test_a_hook_that_cannot_run_fails_rather_than_skipping(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The asymmetry that is the whole point: a forgotten ``chmod`` must not pass quietly.

        Skipping here would recreate the silent-green failure the hook exists to remove --
        the author wrote provisioning, believed it ran, and nothing said otherwise.

        Both the platform flag and ``os.access`` are pinned rather than assumed, because the
        suite runs on Windows too and neither holds there: ``chmod`` cannot clear an execute
        bit that does not exist, and ``os.access`` answers True regardless. Relying on the
        filesystem passed on POSIX and failed on all four Windows cells.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(setup_tasks, "POSIX", True)
        monkeypatch.setattr(setup_tasks.os, "access", lambda *_a, **_k: False)
        self._write(cfg, executable=False)
        with pytest.raises(Failed, match="chmod"):
            setup_tasks.setup(cfg)
        assert recorder.calls == []

    def test_a_platform_that_cannot_start_the_hook_hands_it_to_a_shell(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Windows execs no ``.sh``, so the hook is run *by* ``sh`` rather than *as* one.

        The failure this replaces was not a platform limitation but a wall: ``install`` is a
        prerequisite of every gate, so a consumer whose matrix included ``windows-latest``
        could not adopt the hook at all, whatever the hook did. GitHub's Windows runners ship
        git-bash, so there is a shell to hand it to. See issue #148.

        The execute bit is not asked about on the way past, and that is the same test as
        before under a new name: ``os.access(X_OK)`` reports *every* existing file as
        executable on Windows, so the guard would pass vacuously -- which is why the hook
        here is written *without* the bit and still runs.

        ``which`` is pinned rather than trusted, because this branch is exercised on POSIX
        machines, where the answer would otherwise be a real path that differs per machine.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(setup_tasks, "POSIX", False)
        monkeypatch.setattr(setup_tasks.shutil, "which", lambda name: f"C:\\Git\\{name}.exe")
        hook = self._write(cfg, executable=False)
        setup_tasks.setup(cfg)
        call = recorder.find("C:\\Git\\sh.exe")
        assert call.kind == "tool"
        assert call.flags == [str(hook)]
        assert call.kwargs["cwd"] == cfg.root

    def test_a_platform_with_no_shell_at_all_fails_with_that_reason(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The one Windows case still left, reported as itself rather than as ``WinError 193``.

        A failure rather than a skip, for the reason the missing execute bit is one: the
        repository asked for provisioning and did not get it. Naming ``sh`` is what makes the
        line actionable -- the Win32 error the exec used to produce named the hook instead,
        which sent readers to look at a script that had never started.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(setup_tasks, "POSIX", False)
        monkeypatch.setattr(setup_tasks.shutil, "which", lambda _name: None)
        self._write(cfg, executable=True)
        with pytest.raises(Failed, match=r"no `sh` on PATH"):
            setup_tasks.setup(cfg)
        assert recorder.calls == []

    def test_a_hook_the_os_refuses_to_start_fails_with_the_reason(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, on_posix: None
    ) -> None:
        """An OSError is reported as a failure, not raised as a traceback.

        Windows no longer arrives here -- it is handed a shell instead. What still does is a
        malformed shebang on POSIX (ENOEXEC), and a resolved ``sh`` that will not start. The
        script cannot begin, and a traceback is a poor way to learn that.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
            on_posix: The pinned platform branch.
        """
        self._write(cfg, executable=True)

        def refuse(*_args: str, **_kwargs: object) -> int:
            """Stand in for an OS that will not execute the file.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Raises:
                OSError: Always.
            """
            raise OSError("Exec format error")

        monkeypatch.setattr(setup_tasks, "tool", refuse)
        with pytest.raises(Failed, match=r"could not run local-setup\.sh: Exec format error"):
            setup_tasks.setup(cfg)

    def test_runs_the_hook_from_the_repository_root(self, cfg: Config, recorder: Recorder, on_posix: None) -> None:
        """An absolute path, so it runs whatever the caller's working directory was.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            on_posix: The pinned platform branch.
        """
        hook = self._write(cfg, executable=True)
        setup_tasks.setup(cfg)
        call = recorder.find(str(hook))
        assert call.kind == "tool"
        assert call.kwargs["cwd"] == cfg.root

    @pytest.mark.parametrize("layer", ["python", "rust", "go"])
    def test_every_layers_install_names_it(self, layer: str) -> None:
        """The wiring, per layer -- one insertion point is only enough if all three have it.

        Asserted on the registry rather than on a run, because the failure this guards
        against is a layer added later without the prerequisite: an unresolvable one is
        skipped rather than an error, so it would go unnoticed at runtime.

        Args:
            layer: The language layer.
        """
        assert "setup" in REGISTRY[f"{layer}:install"].needs

    def test_the_hook_precedes_the_dependency_sync(self, cfg: Config, recorder: Recorder, on_posix: None) -> None:
        """A native library needed to *build* a wheel has to be there before ``uv sync``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            on_posix: The pinned platform branch.
        """
        self._write(cfg, executable=True)
        run(["install"], cfg)
        tools = recorder.tools()
        assert tools.index(str(cfg.root / setup_tasks.HOOK)) < tools.index("sync")
