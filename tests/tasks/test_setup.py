"""The tasks in ``rhiza_task.tasks.setup``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import REGISTRY, Failed
from rhiza_task.tasks import (
    setup,
)
from rhiza_task.tasks import setup as setup_tasks

from ..conftest import Recorder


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


def test_the_hook_starts_directly_on_everything_but_windows() -> None:
    """The other tests set the value, so nothing else reads what this platform gave it."""
    assert setup.POSIX is (sys.platform != "win32")
