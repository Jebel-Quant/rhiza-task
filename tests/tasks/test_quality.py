"""The tasks in ``rhiza_task.tasks.quality``."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip, lookup
from rhiza_task.tasks import (
    quality,
)

from ..conftest import Recorder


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

        Globbing would collect every opt-in check as well.
        This is jointview's 60-line Makefile override, as a default.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(cfg)
        call = recorder.find("pytest")
        assert "--pyargs" in call.flags
        assert call.flags[1:] == ["pytest_rhiza.checks.test_pyproject"]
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
        (cfg.root / "README.md").write_text("# Demo\n")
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
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(replace(cfg, pytest_rhiza="  "))
        assert recorder.find("pytest").kwargs["withs"] == ()

    def test_rhiza_test_tells_the_import_check_where_to_look(self, cfg: Config, recorder: Recorder) -> None:
        """``RHIZA_DOCTEST_FOLDERS`` carries ``source_folder`` into the checks.

        Without it ``test_imports`` falls back to a literal ``src``: a green gate that measured
        nothing.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(cfg)
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": cfg.source_folder}

    def test_rhiza_test_honours_a_relocated_source_folder(self, cfg: Config, recorder: Recorder) -> None:
        """A repo declaring ``source-folder = "utils"`` gets that folder checked.

        The default would pass the assertion above by coincidence, since ``source_folder``
        already defaults to ``src``. This is the case that actually failed: rhiza itself
        ships configuration, so its only non-test Python is ``utils/``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        relocated = replace(cfg, source_folder="utils")
        (cfg.root / "README.md").write_text("# Demo\n")
        quality.rhiza_test(relocated)
        assert recorder.find("pytest").kwargs["env"] == {"RHIZA_DOCTEST_FOLDERS": "utils"}

    def test_rhiza_test_without_a_check_starts_no_pytest(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Given no name, pytest would run the project's own suite. The README is still checked.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        cfg = replace(cfg, layers=("go",), rhiza_checks=())
        with pytest.raises(Failed, match=r"README\.md is missing"):
            quality.rhiza_test(cfg)
        assert recorder.calls == []
        assert "no pytest-rhiza check" in capsys.readouterr().out

    def test_rhiza_test_never_deselects_a_check(self, cfg: Config, recorder: Recorder) -> None:
        """No ``-k``: pytest-rhiza's version checks tolerate a release in flight themselves.

        The deselection this replaces named a check removed before pytest-rhiza v0.4.0, so it
        excluded nothing while announcing that it had (#256).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# Demo\n")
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

    def test_todos_skips_an_unreadable_folder_without_losing_the_rest(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A folder nobody may list costs its own hits only (#387).

        Patched for the reason the test above gives.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        for folder in ("locked", "open"):
            (cfg.root / folder).mkdir()
            (cfg.root / folder / "a.py").write_text("# TODO: here\n")
        real = Path.iterdir

        def iterdir(self: Path) -> Iterator[Path]:
            """Refuse the locked folder, and list everything else normally.

            Args:
                self: The folder being listed.

            Returns:
                Its entries.

            Raises:
                PermissionError: When it is the locked folder.
            """
            if self.name == "locked":
                raise PermissionError(self.name)
            return real(self)

        monkeypatch.setattr(Path, "iterdir", iterdir)
        quality.todos(cfg)
        out = capsys.readouterr().out
        assert "open/a.py:1" in out
        assert "1 item(s) found" in out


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


class TestLinks:
    """``links``: lychee ``--offline`` over the README and the docs tree (#246)."""

    def test_checks_the_readme_contributing_and_docs_offline(self, cfg: Config, recorder: Recorder) -> None:
        """Every present input is passed, and the docs glob is left for lychee to expand.

        Headings count in the documents GitHub shows, and not in the docs, where lychee guesses
        the site's anchors wrong.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# demo\n")
        (cfg.root / "CONTRIBUTING.md").write_text("# contributing\n")
        (cfg.root / "docs").mkdir()
        quality.links(cfg)
        documents, docs = recorder.calls
        assert (documents.kind, docs.kind) == ("tool", "tool")
        offline = ["--offline", "--no-progress"]
        assert documents.flags == [*offline, "--include-fragments", "README.md", "CONTRIBUTING.md"]
        assert docs.flags == [*offline, "docs/**/*.md"]

    def test_passes_only_what_exists(self, cfg: Config, recorder: Recorder) -> None:
        """A missing CONTRIBUTING or docs folder is left out rather than handed to lychee.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "README.md").write_text("# demo\n")
        quality.links(cfg)
        assert recorder.find("lychee").flags == ["--offline", "--no-progress", "--include-fragments", "README.md"]
        assert len(recorder.calls) == 1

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


def test_the_hook_path_has_a_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside a repository git answers nothing, and the usual place is assumed.

    Args:
        tmp_path: The root.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setattr(quality, "_git", lambda *_a, **_k: "")
    assert quality._hook_path(tmp_path, "git") == tmp_path / ".git" / "hooks" / "pre-commit"


def test_clean_goes_on_when_a_git_command_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``git fetch`` fails without a network, and what ``git clean`` removed is still shown.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
    """
    seen: dict[str, object] = {}

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Fail every command that changes something.

        Args:
            argv: The command.
            **kwargs: Read for whether its output is hidden.

        Returns:
            The finished process.
        """
        seen[argv[1]] = kwargs["capture_output"]
        return subprocess.CompletedProcess(argv, int(argv[1] in {"clean", "fetch"}), "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: f"/tools/{name}")
    quality.clean(Config.load(root=tmp_path))
    assert seen["clean"] is False
    assert seen["fetch"] is False
    assert seen["for-each-ref"] is True
