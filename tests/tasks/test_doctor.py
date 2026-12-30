"""The tasks in ``rhiza_task.tasks.doctor``."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import REGISTRY, Failed
from rhiza_task.tasks import doctor as doctor_module
from rhiza_task.tasks.doctor import at_least, parse_version


class TestDoctorVersions:
    """doctor.mk's awk version comparison, as two functions."""

    @pytest.mark.parametrize(
        ("output", "expected"),
        [
            ("uv 0.9.2 (abc123 2026-01-01)", (0, 9, 2)),
            ("git version 2.39.5 (Apple Git-154)", (2, 39, 5)),
            ("GNU Make 4.4.1\nBuilt for x86_64", (4, 4, 1)),
            ("no version here", ()),
            ("", ()),
        ],
    )
    def test_parses_the_first_dotted_version(self, output: str, expected: tuple[int, ...]) -> None:
        """One regex replaces five per-tool awk extraction commands.

        Args:
            output: Raw ``--version`` output.
            expected: The parsed version.
        """
        assert parse_version(output) == expected

    @pytest.mark.parametrize(
        ("found", "minimum", "ok"),
        [
            ((0, 9, 2), "0.4.0", True),
            ((0, 4, 0), "0.4.0", True),
            ((0, 3, 9), "0.4.0", False),
            ((2, 39), "2.0.0", True),
            ((1,), "1.0.0", True),
            ((4, 4, 1), "3.8.0", True),
        ],
    )
    def test_compares_versions_component_wise(self, found: tuple[int, ...], minimum: str, ok: bool) -> None:
        """Shorter versions are zero-padded, so ``2.39`` satisfies ``2.0.0``.

        Args:
            found: The installed version.
            minimum: The requirement.
            ok: Whether it should pass.
        """
        assert at_least(found, minimum) is ok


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


def test_doctor_marks_every_kind_of_miss(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing, outdated and unreadable are each a ``[FAIL]``, in the line as in the verdict.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(
        doctor_module, "TOOLS", tuple(doctor_module.Tool(n, "2.0", "https://x") for n in ("none", "old", "odd"))
    )
    monkeypatch.setattr(doctor_module.shutil, "which", lambda name: None if name == "none" else name)
    monkeypatch.setattr(
        doctor_module.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout="1.0" if argv[0] == "old" else "?"),
    )
    with pytest.raises(doctor_module.Failed, match="none, old, odd"):
        doctor_module.doctor(cfg)
    out = capsys.readouterr().out
    assert (out.count("[FAIL]"), out.count("[ OK ]")) == (3, 0)
