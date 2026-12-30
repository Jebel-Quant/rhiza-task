"""The tasks in ``rhiza_task.tasks.github``."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import Skip
from rhiza_task.tasks import github as github_tasks

from ..conftest import Recorder
from .conftest import FRAGMENT_TARGETS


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
