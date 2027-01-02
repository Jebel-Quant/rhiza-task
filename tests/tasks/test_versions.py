"""The version in ``pyproject.toml`` against the release tags, as ``release-state`` checks it.

No test here runs git: :class:`History` answers for it, from a list of commits.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip
from rhiza_task.tasks import quality, versions

BUMP = "[tool.bumpversion]\ncommit = false\ntag = false\n"


def manifest(version: str | None = "1.2.3", bump: str = BUMP, project: str = "") -> str:
    """Write a ``pyproject.toml``.

    Args:
        version: Its version, or None to leave it out.
        bump: The config of bump-my-version.
        project: More lines for ``[project]``.

    Returns:
        The file's text.
    """
    written = f'version = "{version}"\n' if version else ""
    return f'[project]\nname = "demo"\n{written}{project}\n{bump}'


@dataclass
class History:
    """A stand-in for git, in a repository with one branch.

    Attributes:
        commits: The days since each commit and the version it has, the newest first.
        tags: Every tag.
        refs: What the remote's branches are, by the names git knows them under.
        head: What ``origin/HEAD`` is, or empty as after ``actions/checkout``.
        shallow: Whether the history was cut off after the last of the commits.
        calls: Every question asked.
    """

    commits: list[tuple[float, str]] = field(default_factory=lambda: [(0, "1.2.3"), (400, "1.2.2")])
    tags: tuple[str, ...] = ("v1.2.2",)
    refs: tuple[str, ...] = ("refs/remotes/origin/main",)
    head: str = "origin/main"
    shallow: bool = False
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def __call__(self, name: str, *args: str, cwd: Path, check: bool = False) -> str:
        """Answer as ``capture`` does.

        Args:
            name: The program, which is git.
            *args: The question.
            cwd: The repository.
            check: Whether the caller wants to hear of a failure.

        Returns:
            What git prints.
        """
        assert name == "git"
        assert cwd.is_dir()
        assert check == (args[0] == "tag"), "only an unreadable list of tags must not look like an empty one"
        self.calls.append(args)
        numbers = range(len(self.commits))
        known = {"origin/main": 0, "origin/master": 0, **{f"c{n}": n for n in numbers}}
        known |= {f"c{n}^": n + 1 for n in numbers[:-1]}
        if args[0] == "tag":
            return "\n".join(self.tags)
        if args[0] == "symbolic-ref":
            return self.head
        if args[0] == "log":
            assert {"--first-parent", "--no-show-signature"} <= set(args)
            return "\n".join(f"c{n} {int(time.time() - days * 86_400)}" for n, (days, _) in enumerate(self.commits))
        if args[0] == "show":
            commit, _, path = args[1].partition(":")
            assert path == "./pyproject.toml"
            return manifest(self.commits[known[commit]][1]) if commit in known else ""
        if args[1] == "--is-shallow-repository":
            return str(self.shallow).lower()
        return "a0b1c2" if args[-1] in self.refs or args[-1] in known else ""


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> History:
    """Answer for git with a release that was bumped today.

    Args:
        monkeypatch: pytest's patcher.

    Returns:
        The history, for a test to change.
    """
    history = History()
    monkeypatch.setattr(versions, "capture", history)
    return history


def problems(root: Path, capsys: pytest.CaptureFixture[str], **settings: object) -> list[str]:
    """Check a project.

    Args:
        root: The project.
        capsys: pytest's output capture.
        **settings: Its settings.

    Returns:
        The problems it printed, which the failure has to count.
    """
    capsys.readouterr()
    failure = None
    try:
        versions.check(Config.load(root=root, layers=("python",), **settings))
    except Failed as error:
        failure = error
    found = [
        line.removeprefix("[ERROR] ") for line in capsys.readouterr().out.splitlines() if line.startswith("[ERROR] ")
    ]
    if failure:
        assert failure.code == 1
        assert not found or str(failure).startswith(f"{len(found)} problem(s)")
        return found or [str(failure)]
    assert found == []
    return []


@pytest.mark.parametrize(
    ("files", "said"),
    [
        ({"pyproject.toml": manifest()}, []),
        ({"pyproject.toml": manifest(), "setup.cfg": "[metadata]\n", ".bumpversion.toml": "a = = b"}, []),
        ({"pyproject.toml": manifest(bump=f'{BUMP}current_version = "1.2.3"\n')}, []),
        ({"pyproject.toml": manifest("1.2.3rc1")}, []),
        # Commits and tags, which is fine where /rhiza:release does not do it.
        ({"pyproject.toml": manifest(bump=BUMP.replace("false", "true"))}, []),
        ({}, ["there is no readable pyproject.toml"]),
        ({"pyproject.toml": "[tool.other]\n"}, ["pyproject.toml has no [project] version"]),
        ({"pyproject.toml": "project = 1\n"}, ["pyproject.toml has no [project] version"]),
        ({"pyproject.toml": manifest(None, project='dynamic = ["urls"]\n')}, ["pyproject.toml has no [project] ver"]),
        ({"pyproject.toml": manifest("1.2")}, ["the version '1.2' is not MAJOR.MINOR.PATCH"]),
        ({"pyproject.toml": manifest(bump="")}, ["bump-my-version has no config in .bumpversion.toml"]),
        (
            {"pyproject.toml": manifest(), ".bumpversion.toml": BUMP, "setup.cfg": "[bumpversion]\n"},
            ["bump-my-version reads .bumpversion.toml, setup.cfg before pyproject.toml"],
        ),
        (
            {"pyproject.toml": manifest("1.2", f'{BUMP}current_version = "1.0.0"\n')},
            ["[tool.bumpversion] says current_version = '1.0.0', but the version is '1.2'", "the version '1.2' is not"],
        ),
    ],
)
def test_the_version_and_its_config(
    files: dict[str, str], said: list[str], tmp_path: Path, git: History, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every problem is named in one run.

    Args:
        files: The project.
        said: How each of its problems begins.
        tmp_path: pytest's temporary directory.
        git: The stand-in for git.
        capsys: pytest's output capture.
    """
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    found = problems(tmp_path, capsys)
    assert len(found) == len(said)
    for problem, start in zip(found, said, strict=True):
        assert problem.startswith(start)


def test_a_broken_manifest_is_a_failure(cfg: Config) -> None:
    """Loading the settings reports it first, unless it broke since.

    Args:
        cfg: The resolved config.
    """
    (cfg.root / "pyproject.toml").write_text("[project")
    with pytest.raises(Failed, match=r"no readable pyproject\.toml"):
        versions.check(cfg)


def test_only_the_rhiza_release_commits_and_tags(
    tmp_path: Path, git: History, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project says so with a setting or with the template's file, whoever supplies the version.

    Args:
        tmp_path: pytest's temporary directory.
        git: The stand-in for git.
        capsys: pytest's output capture.
    """
    said = [
        f"[tool.bumpversion] {key} must be false, because /rhiza:release does that itself" for key in ("commit", "tag")
    ]
    both = BUMP.replace("false", "true")
    for text in (manifest(bump=both), manifest(None, both, 'dynamic = ["version"]\n')):
        (tmp_path / "pyproject.toml").write_text(text)
        assert problems(tmp_path, capsys) == []
        assert problems(tmp_path, capsys, release_flow=True) == said
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / "template.yml").write_text("ref: v1\n")
    assert problems(tmp_path, capsys) == said
    (tmp_path / "pyproject.toml").write_text(manifest())
    assert problems(tmp_path, capsys) == []


def test_a_version_from_git_is_not_compared_with_git(
    tmp_path: Path, git: History, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nor does it need a config for a bump.

    Args:
        tmp_path: pytest's temporary directory.
        git: The stand-in for git.
        capsys: pytest's output capture.
    """
    (tmp_path / "pyproject.toml").write_text(manifest(None, "", 'dynamic = ["version"]\n'))
    versions.check(Config.load(root=tmp_path))
    assert "[INFO] the version comes from git" in capsys.readouterr().out
    assert git.calls == []


BEHIND = ["the version 1.2.3 is behind the newest tag v1.10.0, so the next release would reuse an old number"]
STALLED = [
    "the version 1.2.3 has been on origin/main for 4 days without a tag, and the newest is v1.2.2: "
    "its release was never finished. Tag it, or raise release_grace_days"
]


@pytest.mark.parametrize(
    ("history", "said"),
    [
        (History(commits=[(400, "1.2.3")], tags=("v1.2.3", "v1.2.3-rc1", "v1.2.2")), []),
        (History(tags=("v1.9.0", "v1.10.0")), BEHIND),
        (History(), []),
        (History(commits=[(3.9, "1.2.3"), (400, "1.2.2")]), []),
        (History(commits=[(4.1, "1.2.3"), (400, "1.2.2")]), STALLED),
        # A later commit that changed something else in the file is not the bump.
        (History(commits=[(0, "1.2.3"), (4.1, "1.2.3"), (400, "1.2.2")]), STALLED),
        # The first version this project had, and the first one it ever committed.
        (History(commits=[(4.1, "1.2.3")]), STALLED),
        (History(commits=[(4.1, "1.2.3"), (9, "1.2.2")], head=""), STALLED),
        # The quote makes the older file one that cannot be parsed.
        (History(commits=[(4.1, "1.2.3"), (9, '1"')]), STALLED),
        # Only the release's pull request has the version.
        (History(commits=[(400, "1.2.2")]), []),
        # A short history is enough when it has the commit before the bump.
        (History(commits=[(4.1, "1.2.3"), (9, "1.2.2")], shallow=True), STALLED),
    ],
)
def test_a_release_is_finished_in_time(
    history: History,
    said: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Being ahead of the tags is normal for a few days, and being behind never is.

    Args:
        history: The stand-in for git.
        said: The problems.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(versions, "capture", history)
    (tmp_path / "pyproject.toml").write_text(manifest())
    assert problems(tmp_path, capsys) == said
    if said == STALLED:
        assert problems(tmp_path, capsys, release_grace_days=4) == []


def test_master_is_a_default_branch_too(tmp_path: Path, git: History, capsys: pytest.CaptureFixture[str]) -> None:
    """Where git does not say which it is, ``main`` comes first.

    Args:
        tmp_path: pytest's temporary directory.
        git: The stand-in for git.
        capsys: pytest's output capture.
    """
    (tmp_path / "pyproject.toml").write_text(manifest())
    git.head, git.commits = "", [(9, "1.2.3")]
    for refs, name in (
        (("refs/remotes/origin/master",), "origin/master"),
        (("refs/remotes/origin/master", "refs/remotes/origin/main"), "origin/main"),
    ):
        git.refs = refs
        assert f"has been on {name} for 9 days" in problems(tmp_path, capsys)[0]


@pytest.mark.parametrize(
    ("history", "said"),
    [
        (History(tags=()), "no release tag"),
        (History(tags=("nightly", "2024", "vendored")), "no release tag"),
        (History(head="", refs=()), "git does not know the default branch"),
        (History(commits=[(0, "1.2.3")], shallow=True), "the history is too short"),
    ],
)
def test_what_git_cannot_answer_is_not_a_pass(
    history: History,
    said: str,
    cfg: Config,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A problem with the config is still reported, and then that is what counts.

    Args:
        history: The stand-in for git.
        said: The reason given.
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(versions, "capture", history)
    (cfg.root / "pyproject.toml").write_text(manifest())
    with pytest.raises(Skip, match=said):
        quality.release_state(cfg)
    (cfg.root / "pyproject.toml").write_text(manifest(bump=""))
    assert len(problems(cfg.root, capsys)) == 1


def test_unreadable_tags_are_not_an_empty_list(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git refuses a checkout that another user owns, and says so.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
    """

    def refuse(*_args: str, **_kwargs: object) -> str:
        """Fail as git does.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            Failed: Always.
        """
        raise Failed(128, "git tag failed: dubious ownership")

    monkeypatch.setattr(versions, "capture", refuse)
    (cfg.root / "pyproject.toml").write_text(manifest())
    with pytest.raises(Skip, match="cannot read the tags: git tag failed: dubious ownership"):
        versions.check(cfg)


@pytest.mark.usefixtures("recorder")
def test_rhiza_test_checks_the_version_of_a_python_project(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """There a gap is a warning, also under ``--strict``: rhiza's CI runs it without the tags.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(versions, "capture", History(tags=()))
    (cfg.root / "README.md").write_text("# Demo\n")
    (cfg.root / "pyproject.toml").write_text(manifest())
    quality.rhiza_test(replace(cfg, strict=True))
    assert "[WARN] release-state: no release tag" in capsys.readouterr().out
    (cfg.root / "pyproject.toml").write_text(manifest("1.2"))
    with pytest.raises(Failed, match="problem"):
        quality.rhiza_test(cfg)
    quality.rhiza_test(replace(cfg, layers=("go",)))
