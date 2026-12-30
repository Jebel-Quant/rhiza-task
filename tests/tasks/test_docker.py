"""The tasks in ``rhiza_task.tasks.docker``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from rhiza_task import runner
from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip
from rhiza_task.tasks import docker as docker_tasks

from ..conftest import Recorder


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
