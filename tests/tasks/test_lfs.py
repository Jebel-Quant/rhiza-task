"""The tasks in ``rhiza_task.tasks.lfs``."""

from __future__ import annotations

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.runner import Status
from rhiza_task.spec import Failed
from rhiza_task.tasks import lfs as lfs_tasks

from ..conftest import Recorder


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
