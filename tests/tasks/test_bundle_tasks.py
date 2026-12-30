"""The five bundle-owned fragments, as tasks: github, docker, lfs, paper, presentation.

These were the fragments `.rhiza/make.d/` could not retire, because no task answered for
their targets. What is asserted here is what a make dry run could not: the argument vector
each one builds, and the outcome when the tool it wraps is not installed.

Every test patches ``shutil.which`` rather than the individual ``have`` bindings.
:meth:`~rhiza_task.spec.Guard.check`, :func:`~rhiza_task.spec.have` and the task bodies all
reach the same function, so one patch covers the guard and the body and they cannot
disagree about whether a tool is present.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import REGISTRY, Failed, Guard, Skip
from rhiza_task.tasks import docker as docker_tasks
from rhiza_task.tasks import github as github_tasks
from rhiza_task.tasks import lfs as lfs_tasks
from rhiza_task.tasks import paper as paper_tasks
from rhiza_task.tasks import presentation as presentation_tasks

from ..conftest import Recorder

FRAGMENT_TARGETS = {
    "github.mk": ("view-prs", "view-issues", "failed-workflows", "workflow-status", "latest-release", "whoami"),
    "docker.mk": ("docker-build", "docker-run", "docker-clean"),
    "lfs.mk": ("lfs-install", "lfs-pull", "lfs-track", "lfs-status"),
    "paper.mk": ("paper", "paper-clean"),
    "presentation.mk": ("presentation", "presentation-pdf", "presentation-serve"),
}
"""Every target the five surviving fragments defined, minus the internal guards.

``require-gh``, ``gh-install`` and ``require-marp`` are absent on purpose: two were the
same "is it installed?" question spelled twice, and the third installed a global npm
package as a side effect. See the modules' docstrings.
"""


@pytest.fixture
def present(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Control which executables the tasks believe are installed.

    Args:
        monkeypatch: pytest's patcher.

    Returns:
        A mutable set of tool names; add to it to make a tool present.
    """
    installed: set[str] = set()

    def fake_which(name: str, *args: object, **kwargs: object) -> str | None:
        """Report a tool as found only when the test asked for it.

        Args:
            name: Executable name.
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            A fake absolute path, or None.
        """
        return f"/fake/{name}" if name in installed else None

    monkeypatch.setattr(shutil, "which", fake_which)
    return installed


def test_every_retired_target_has_a_task() -> None:
    """No fragment target loses its name in the move to the CLI.

    The point of the migration is that ``make view-prs`` keeps working through the shim's
    catch-all, which it only does if the task is spelled identically.
    """
    for fragment, targets in FRAGMENT_TARGETS.items():
        for target in targets:
            assert target in REGISTRY, f"{fragment}'s {target} has no task"
            assert REGISTRY[target].layer is None, f"{target} should be language-neutral"


def _add_dockerfile(root: Path) -> None:
    """Write ``docker/Dockerfile``.

    Args:
        root: The repository root.
    """
    (root / "docker").mkdir()
    (root / "docker" / "Dockerfile").write_text("FROM scratch\n")


BUNDLE_EVIDENCE: dict[str, Callable[[Path], object]] = {
    "docker.mk": _add_dockerfile,
    "lfs.mk": lambda root: (root / ".gitattributes").write_text("*.parquet filter=lfs diff=lfs merge=lfs -text\n"),
    "paper.mk": lambda root: (root / "docs" / "paper").mkdir(parents=True),
    "presentation.mk": lambda root: (root / "PRESENTATION.md").write_text("# Slides\n"),
}
"""What a repository that has adopted each bundle contains, and so what ``list`` looks for.

``github.mk`` is absent on purpose: its helpers query the forge, and every repository
rhiza manages has one, so they apply everywhere.
"""


class TestApplies:
    """``list`` shows a bundle's tasks only where the repository uses the bundle."""

    @pytest.mark.parametrize("fragment", sorted(BUNDLE_EVIDENCE))
    def test_a_bundle_applies_only_once_its_evidence_exists(self, fragment: str, cfg: Config) -> None:
        """Every target of the fragment is out of ``list`` in a bare repo and back once it is used.

        Args:
            fragment: The make fragment whose targets are checked.
            cfg: A config resolved against a repository with none of the bundles' files.
        """
        specs = [REGISTRY[target] for target in FRAGMENT_TARGETS[fragment]]
        assert all(spec.applies is not None and not spec.applies(cfg) for spec in specs)
        BUNDLE_EVIDENCE[fragment](cfg.root)
        assert all(spec.applies is not None and spec.applies(cfg) for spec in specs)

    def test_github_helpers_apply_everywhere(self) -> None:
        """The forge helpers carry no predicate, so ``list`` always shows them."""
        assert all(REGISTRY[target].applies is None for target in FRAGMENT_TARGETS["github.mk"])

    def test_gitattributes_without_an_lfs_filter_is_not_lfs(self, cfg: Config) -> None:
        """A ``.gitattributes`` that only normalises line endings has not adopted LFS.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / ".gitattributes").write_text("* text=auto eol=lf\n")
        assert not lfs_tasks.uses_lfs(cfg)


class TestToolGuard:
    """``Guard(tool=...)``, which is what ``require-gh`` and ``require-marp`` were."""

    def test_missing_tool_skips_with_the_reason(self, present: set[str], tmp_path) -> None:
        """An absent tool is a skip carrying the install hint.

        Args:
            present: The installed-tool set, left empty.
            tmp_path: pytest's temporary directory.
        """
        with pytest.raises(Skip, match="install from"):
            Guard(tool="gh", reason="gh not found; install from https://example.invalid").check(tmp_path, {})

    def test_present_tool_passes(self, present: set[str], tmp_path) -> None:
        """A present tool satisfies the guard.

        Args:
            present: The installed-tool set.
            tmp_path: pytest's temporary directory.
        """
        present.add("gh")
        Guard(tool="gh").check(tmp_path, {})

    def test_strict_turns_a_missing_tool_into_a_failure(self, repo, present: set[str]) -> None:
        """``--strict`` is how a caller opts into the fragment's hard-fail behaviour.

        Args:
            repo: The throwaway repository.
            present: The installed-tool set, left empty.
        """
        state = runner.run(["view-prs"], Config.load(root=repo, strict=True))
        assert state.results[0].status is Status.FAILED


class TestGitHub:
    """github.mk's six helpers."""

    def test_view_prs_asks_gh_for_the_fields_the_template_renders(
        self, cfg: Config, recorder: Recorder, present: set[str]
    ) -> None:
        """Every column in the template is requested in ``--json``.

        A mismatch is silent in gh: an unrequested field renders as empty rather than as
        an error, so the table loses a column and nothing says why.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("gh")
        github_tasks.view_prs(cfg)
        call = recorder.find("gh")
        fields = call.flags[call.flags.index("--json") + 1].split(",")
        assert fields == ["number", "title", "author", "headRefName", "updatedAt"]
        for field in ("number", "title", "author.login", "headRefName", "updatedAt"):
            assert field in github_tasks.PR_TEMPLATE

    def test_issue_template_renders_the_label_names(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """The labels column plucks names out of the label objects, as github.mk does.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("gh")
        github_tasks.view_issues(cfg)
        assert recorder.find("gh").flags[:2] == ["issue", "list"]
        assert 'pluck "name" .labels' in github_tasks.ISSUE_TEMPLATE

    def test_failed_workflows_asks_only_for_failures(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """The status filter and the limit are the recipe's.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("gh")
        github_tasks.failed_workflows(cfg)
        flags = recorder.find("gh").flags
        assert flags[:2] == ["run", "list"]
        assert "--status" in flags
        assert flags[flags.index("--status") + 1] == "failure"
        assert flags[flags.index("--limit") + 1] == "10"

    def test_workflow_status_uses_the_first_matching_workflow(
        self, cfg: Config, recorder: Recorder, present: set[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``head -1`` over the jq output, without a shell.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            monkeypatch: pytest's patcher.
        """
        present.add("gh")
        monkeypatch.setattr(github_tasks, "capture", _canned("Release\nRelease notes\n"))
        github_tasks.workflow_status(cfg)
        flags = recorder.find("gh").flags
        assert flags[flags.index("--workflow") + 1] == "Release"

    def test_workflow_status_skips_a_repo_with_no_release_workflow(
        self, cfg: Config, recorder: Recorder, present: set[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The WARN branch of the recipe, as a skip.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            monkeypatch: pytest's patcher.
        """
        present.add("gh")
        monkeypatch.setattr(github_tasks, "capture", _canned(""))
        with pytest.raises(Skip, match="no release workflow"):
            github_tasks.workflow_status(cfg)
        assert recorder.calls == []

    def test_latest_release_skips_when_there_are_none(
        self, cfg: Config, recorder: Recorder, present: set[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A repository with no release reports that rather than showing gh's error.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            monkeypatch: pytest's patcher.
        """
        present.add("gh")
        monkeypatch.setattr(github_tasks, "capture", _canned(""))
        with pytest.raises(Skip, match="no releases"):
            github_tasks.latest_release(cfg)
        assert recorder.calls == []

    @pytest.mark.parametrize("name", ["workflow_status", "latest_release"])
    def test_a_failing_gh_is_not_an_empty_answer(self, cfg: Config, recorder: Recorder, name: str) -> None:
        """Both probes ask for a failure to be raised, and use a command that has one (#417).

        ``gh release view`` exits 1 for a repository without releases too, so it cannot tell
        the two apart.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            name: The task's function.
        """
        with pytest.raises(Skip):
            getattr(github_tasks, name)(cfg)
        (probe,) = recorder.calls
        assert probe.kwargs["check"] is True
        assert probe.args[2] == "list"

    def test_latest_release_renders_when_one_exists(
        self, cfg: Config, recorder: Recorder, present: set[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The probe's success leads to the full templated view.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            monkeypatch: pytest's patcher.
        """
        present.add("gh")
        monkeypatch.setattr(github_tasks, "capture", _canned("v1.2.3"))
        github_tasks.latest_release(cfg)
        assert recorder.find("gh").flags[:2] == ["release", "view"]

    def test_whoami_template_survived_makes_dollar_escaping(
        self, cfg: Config, recorder: Recorder, present: set[str]
    ) -> None:
        """``$$host`` in the recipe is ``$host`` in the template gh actually parses.

        make doubles a dollar to pass one through, so a literal transcription of the
        recipe would hand gh a template referring to the undefined variable ``$$host``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("gh")
        github_tasks.whoami(cfg)
        assert recorder.find("gh").flags[:2] == ["auth", "status"]
        assert "{{range $host, $accounts := .hosts}}" in github_tasks.WHOAMI_TEMPLATE
        assert "$$" not in github_tasks.WHOAMI_TEMPLATE

    def test_every_helper_skips_without_gh(self, repo, present: set[str]) -> None:
        """No task in the module runs anything on a machine without gh.

        Args:
            repo: The throwaway repository.
            present: The installed-tool set, left empty.
        """
        state = runner.run(list(FRAGMENT_TARGETS["github.mk"]), Config.load(root=repo))
        assert {r.status for r in state.results} == {Status.SKIPPED}
        assert all("gh not found" in r.detail for r in state.results)


class TestDocker:
    """docker.mk's three targets."""

    @pytest.fixture
    def dockerfile(self, repo) -> None:
        """Give the throwaway repository a Dockerfile.

        Args:
            repo: The repository root.
        """
        (repo / "docker").mkdir()
        (repo / "docker" / "Dockerfile").write_text("FROM scratch\n")

    def test_build_skips_without_a_dockerfile(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """A repo that adopted the bundle but wrote no Dockerfile is skipped, not failed.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("docker")
        with pytest.raises(Skip, match=re.escape("docker/Dockerfile")):
            docker_tasks.docker_build(cfg)
        assert recorder.calls == []

    def test_build_tags_after_the_directory_and_passes_the_python_version(
        self, cfg: Config, recorder: Recorder, present: set[str], dockerfile: None
    ) -> None:
        """``$(shell basename $(CURDIR))`` as a default, and the PYTHON_VERSION build arg.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
        """
        present.add("docker")
        docker_tasks.docker_build(cfg)
        flags = recorder.find("docker").flags
        assert flags[:2] == ["buildx", "build"]
        assert flags[flags.index("--tag") + 1] == f"{docker_tasks.image_name(cfg)}:latest"
        assert flags[flags.index("--build-arg") + 1] == f"PYTHON_VERSION={cfg.python_version}"
        assert flags[flags.index("--file") + 1] == "docker/Dockerfile"
        assert flags[-1] == "."

    def test_build_passes_no_secret_when_none_is_set(
        self, cfg: Config, recorder: Recorder, present: set[str], dockerfile: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Unset variables produce no ``--secret`` flag, because buildx fails on an unreadable one.

        ``--secret id=x,env=X`` with ``X`` unset is ``failed to read secret X from env``, so
        the flag must be absent rather than pointing at nothing. The empty string counts as
        unset: an empty mount is what the Dockerfile's ``[ -s ]`` guard skips anyway.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
            monkeypatch: pytest's patcher.
        """
        present.add("docker")
        monkeypatch.delenv("GH_PAT", raising=False)
        monkeypatch.setenv("UV_EXTRA_INDEX_URL", "")
        docker_tasks.docker_build(cfg)
        assert "--secret" not in recorder.find("docker").flags

    def test_build_forwards_each_set_secret_by_env_not_build_arg(
        self, cfg: Config, recorder: Recorder, present: set[str], dockerfile: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every set variable in ``BUILD_SECRETS`` becomes one ``--secret id=…,env=…`` pair.

        The value itself never appears in the vector -- buildx reads it from the environment
        -- and it is never a ``--build-arg``, which ``docker history`` would show.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
            monkeypatch: pytest's patcher.
        """
        present.add("docker")
        monkeypatch.setenv("GH_PAT", "ghp_secret")
        monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://user:token@pypi.example.com/simple")
        docker_tasks.docker_build(cfg)
        flags = recorder.find("docker").flags
        secrets = [flags[i + 1] for i, flag in enumerate(flags) if flag == "--secret"]
        assert secrets == ["id=gh_pat,env=GH_PAT", "id=uv_extra_index_url,env=UV_EXTRA_INDEX_URL"]
        assert not any("ghp_secret" in flag or "token" in flag for flag in flags)
        assert [flags[i + 1] for i, flag in enumerate(flags) if flag == "--build-arg"] == [
            f"PYTHON_VERSION={cfg.python_version}"
        ]
        assert flags[-1] == "."

    def test_build_forwards_only_the_set_secret(
        self, cfg: Config, recorder: Recorder, present: set[str], dockerfile: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One set and one unset variable yields exactly one ``--secret``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
            monkeypatch: pytest's patcher.
        """
        present.add("docker")
        monkeypatch.delenv("GH_PAT", raising=False)
        monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://pypi.example.com/simple")
        docker_tasks.docker_build(cfg)
        flags = recorder.find("docker").flags
        assert flags.count("--secret") == 1
        assert flags[flags.index("--secret") + 1] == "id=uv_extra_index_url,env=UV_EXTRA_INDEX_URL"

    def test_image_name_is_overridable(self, repo, recorder: Recorder, present: set[str], dockerfile: None) -> None:
        """``docker_image`` in the manifest wins over the directory name.

        Args:
            repo: The throwaway repository.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
        """
        present.add("docker")
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n\n[tool.rhiza-task]\ndocker-image = "demo-app"\n'
        )
        docker_tasks.docker_build(Config.load(root=repo))
        assert "demo-app:latest" in recorder.find("docker").flags

    @pytest.mark.parametrize(
        ("folder", "image"),
        [
            ("demo", "demo"),
            ("my-repo_v1.2", "my-repo_v1.2"),
            ("a__b--c", "a__b--c"),
            ("TinyRepo", "tinyrepo"),
            ("My Repo", "my-repo"),
            ("a.-b", "a-b"),
            ("_private.", "private"),
            ("---", "image"),
        ],
    )
    def test_the_folder_name_becomes_one_docker_accepts(self, tmp_path: Path, folder: str, image: str) -> None:
        """Capitals and other characters docker refuses are adjusted, valid names are not (#341).

        Args:
            tmp_path: pytest's temporary directory.
            folder: The repository directory's name.
            image: The image name expected from it.
        """
        root = tmp_path / folder
        root.mkdir()
        assert docker_tasks.image_name(Config.load(root=root)) == image

    def test_an_explicit_image_name_is_not_adjusted(self, tmp_path: Path) -> None:
        """A registry and path pass through, and so does a name docker will refuse.

        Args:
            tmp_path: pytest's temporary directory.
        """
        cfg = Config.load(root=tmp_path, docker_image="ghcr.io/Org/demo")
        assert docker_tasks.image_name(cfg) == "ghcr.io/Org/demo"

    def test_run_builds_first(self, repo, recorder: Recorder, present: set[str], dockerfile: None) -> None:
        """``docker-run: docker-build`` survives as a prerequisite.

        Args:
            repo: The throwaway repository.
            recorder: The uv recorder.
            present: The installed-tool set.
            dockerfile: Writes the Dockerfile.
        """
        present.add("docker")
        state = runner.run(["docker-run"], Config.load(root=repo))
        assert [r.name for r in state.results] == ["docker-build", "docker-run"]
        assert [c.args[1] for c in recorder.calls] == ["buildx", "run"]

    def test_clean_tolerates_a_missing_image(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """Removing what was never built is not a failure, but a docker that fails is (#425).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, whose ``capture`` answers that there is no image.
            present: The installed-tool set.
        """
        present.add("docker")
        docker_tasks.docker_clean(cfg)
        (question,) = recorder.calls
        assert question.args[:4] == ("docker", "image", "ls", "--quiet")
        assert question.kwargs["check"] is True

    def test_clean_removes_the_image_and_reports_a_refusal(
        self, cfg: Config, recorder: Recorder, present: set[str]
    ) -> None:
        """An image that is there is removed, and docker's refusal to do so is not hidden (#425).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("docker")
        recorder.outputs = ["0123456789ab"]
        recorder.codes = [1]
        with pytest.raises(Failed):
            docker_tasks.docker_clean(cfg)
        assert recorder.calls[-1].args == ("docker", "rmi", f"{docker_tasks.image_name(cfg)}:latest")


class TestGitLfs:
    """lfs.mk's four targets, one of which changed behaviour on purpose."""

    def test_install_fails_with_a_platform_hint_when_the_binary_is_absent(
        self, cfg: Config, recorder: Recorder, present: set[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The 50 lines of download-and-extract shell became an actionable message.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set, left empty.
            capsys: pytest's output capture.
        """
        with pytest.raises(Failed, match="git-lfs is not installed"):
            lfs_tasks.lfs_install(cfg)
        assert lfs_tasks.install_hint() in capsys.readouterr().out
        assert recorder.calls == []

    def test_install_configures_the_repository(self, cfg: Config, recorder: Recorder, present: set[str]) -> None:
        """What the macOS branch's last line did, and the only part of it that stuck.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            present: The installed-tool set.
        """
        present.add("git-lfs")
        lfs_tasks.lfs_install(cfg)
        assert recorder.find("git").flags == ["lfs", "install"]

    @pytest.mark.parametrize(
        ("name", "subcommand"),
        [("lfs-pull", "pull"), ("lfs-track", "track"), ("lfs-status", "status")],
    )
    def test_thin_wrappers(self, repo, recorder: Recorder, present: set[str], name: str, subcommand: str) -> None:
        """Each remaining target is one git subcommand.

        Args:
            repo: The throwaway repository.
            recorder: The uv recorder.
            present: The installed-tool set.
            name: The task name.
            subcommand: The git-lfs subcommand it must invoke.
        """
        present.add("git-lfs")
        state = runner.run([name], Config.load(root=repo))
        assert state.results[0].status is Status.OK
        assert recorder.find("git").flags == ["lfs", subcommand]

    def test_wrappers_skip_without_the_binary(self, repo, present: set[str]) -> None:
        """``git lfs pull`` without git-lfs is an unknown-command error; this is clearer.

        Args:
            repo: The throwaway repository.
            present: The installed-tool set, left empty.
        """
        state = runner.run(["lfs-pull"], Config.load(root=repo))
        assert state.results[0].status is Status.SKIPPED
        assert "git-lfs not found" in state.results[0].detail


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


def _canned(text: str) -> Callable[..., str]:
    """Build a stand-in for :func:`~rhiza_task.uv.capture`.

    Args:
        text: What the faked command should have written to stdout.

    Returns:
        A callable accepting capture's signature and returning ``text``.
    """

    def fake(*args: object, **kwargs: object) -> str:
        """Return the canned output.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            The canned stdout.
        """
        return text

    return fake
