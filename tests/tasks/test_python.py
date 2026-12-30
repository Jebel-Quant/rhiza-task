"""The other Python tasks: ``install``, ``typecheck``, ``deps``, ``security`` and the rest."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.runner import Status, run
from rhiza_task.spec import Failed, Measured, Skip, lookup
from rhiza_task.tasks import python, quality

from ..conftest import Recorder


class TestInstall:
    """python.mk's ``install``."""

    def test_creates_the_venv_and_syncs_frozen(self, cfg: Config, recorder: Recorder) -> None:
        """With a lock file present, the sync is ``--frozen``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "uv.lock").write_text("")
        python.install(cfg)
        sync = next(c for c in recorder.calls if c.tool == "sync")
        assert "--frozen" in sync.flags
        assert "--inexact" in sync.flags

    def test_syncs_unfrozen_without_a_lock_file(self, cfg: Config, recorder: Recorder) -> None:
        """With no lock file, uv is allowed to resolve.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.install(cfg)
        sync = next(c for c in recorder.calls if c.tool == "sync")
        assert "--frozen" not in sync.flags

    def test_stale_lock_file_fails_with_guidance(self, cfg: Config, recorder: Recorder) -> None:
        """An out-of-sync lock file fails, naming the fix.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / "uv.lock").write_text("")
        recorder.codes = [0, 1]  # venv ok, `lock --check` reports drift
        with pytest.raises(Failed, match="uv lock"):
            python.install(cfg)

    def test_skips_a_project_without_a_manifest(self, tmp_path: Path, recorder: Recorder) -> None:
        """No ``pyproject.toml`` is a skip, not a failure.

        Args:
            tmp_path: An empty repository.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="pyproject"):
            python.install(Config.load(root=tmp_path))

    def test_reuses_an_existing_virtualenv(
        self, cfg: Config, recorder: Recorder, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A second run does not recreate the environment, and names the one it reused.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            capsys: pytest's output capture.
        """
        (cfg.root / ".venv").mkdir()
        python.install(cfg)
        assert "venv" not in recorder.tools()
        assert str(cfg.root / ".venv") in capsys.readouterr().out


class TestTypecheck:
    """python.mk's ``typecheck``, including the ty/mypy asymmetry."""

    def test_ty_only_by_default(self, cfg: Config, recorder: Recorder) -> None:
        """One checker, no ``--strict``.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.typecheck(cfg)
        assert recorder.tools() == ["ty"]
        assert recorder.find("ty").flags == ["check", "--error-on-warning", "src"]

    def test_ty_warnings_fail_whatever_version_runs(self, repo: Path, recorder: Recorder) -> None:
        """``--error-on-warning`` survives a moved pin, so a warning-only run never passes.

        ty 0.0.78 already exits 1 on a warning; the flag is what keeps that true for a
        consumer whose ``ty_version`` names a release with another default.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.typecheck(Config.load(root=repo, ty_version=">=0.0.18"))
        assert "--error-on-warning" in recorder.find("ty").flags

    def test_provisions_ty_at_the_pinned_version(self, cfg: Config, recorder: Recorder) -> None:
        """``--with ty`` bare made the verdict a fact about the day the job ran -- see #170.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.typecheck(cfg)
        assert recorder.find("ty").kwargs["withs"] == (f"ty{cfg.ty_version}",)
        assert cfg.ty_version.startswith("==")

    def test_a_consumer_can_move_or_drop_the_pin(self, repo: Path, recorder: Recorder) -> None:
        """Both versions are settings, so the answer this package ships is not the only one.

        An empty value is the bare name again -- whatever is newest -- which is why it is
        spellable in the manifest at all.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.typecheck(Config.load(root=repo, typechecker="both", ty_version=">=0.0.18", mypy_version="==1.18.2"))
        assert recorder.find("ty").kwargs["withs"] == ("ty>=0.0.18",)
        assert recorder.find("mypy").kwargs["withs"] == ("mypy==1.18.2",)
        recorder.calls.clear()
        python.typecheck(Config.load(root=repo, ty_version=""))
        assert recorder.find("ty").kwargs["withs"] == ("ty",)

    def test_both_runs_ty_then_mypy_strict(self, repo: Path, recorder: Recorder) -> None:
        """``both`` runs them in order, and only mypy gets ``--strict``.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        cfg = Config.load(root=repo, typechecker="both")
        python.typecheck(cfg)
        assert recorder.tools() == ["ty", "mypy"]
        assert recorder.find("mypy").flags == ["--strict", "src"]
        # The default: mypy is pinned like ty, since mypy 2.5.0 turned unchanged consumers
        # red overnight (#281).
        assert recorder.find("mypy").kwargs["withs"] == ("mypy==2.5.0",)
        assert cfg.mypy_version == "==2.5.0"


class TestDerivedAccumulators:
    """The ``+=`` accumulators, replaced by derivation from the registry."""

    def test_deps_adds_the_marimo_folder_and_dep004(self, cfg: Config, recorder: Recorder) -> None:
        """marimo.mk's two ``+=`` lines, derived instead of accumulated.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        cfg.path("marimo_folder").mkdir(parents=True)
        python.deps(cfg)
        flags = recorder.find("deptry").flags
        assert cfg.marimo_folder in [*recorder.find("deptry").args]
        assert "DEP004" in flags

    def test_deps_runs_deptry_in_the_project_environment(self, cfg: Config, recorder: Recorder) -> None:
        """The deps task runs deptry via ``uv run --with deptry``, never an isolated ``uvx`` (#222).

        deptry maps a distribution to its import name from *installed* metadata. Under
        ``uvx`` the project's packages are absent, so ``pyyaml``/``yaml`` is reported as both
        missing and unused unless the consumer hand-maintains a module-name map.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.deps(cfg)
        call = recorder.find("deptry")
        assert call.kind == "uv_run"
        assert call.kwargs["withs"] == (f"deptry{cfg.deptry_version}",)
        assert not call.kwargs.get("no_project")
        assert call.flags == [cfg.source_folder]
        assert not [c for c in recorder.calls if c.kind == "uvx" and c.tool == "deptry"]

    def test_deps_omits_dep004_without_notebooks(self, cfg: Config, recorder: Recorder) -> None:
        """No notebook folder, no notebook-specific ignore.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.deps(cfg)
        assert "DEP004" not in recorder.find("deptry").flags

    def test_deps_skips_when_nothing_to_scan(self, tmp_path: Path, recorder: Recorder) -> None:
        """With no source and no notebooks there is nothing to check.

        Args:
            tmp_path: An empty repository.
            recorder: The uv recorder.
        """
        with pytest.raises(Skip, match="deptry"):
            python.deps(Config.load(root=tmp_path))

    def test_license_exempts_docutils_and_keeps_partial_match(self, cfg: Config, recorder: Recorder) -> None:
        """``--partial-match`` is present, and marimo's docutils exemption is derived.

        Without ``--partial-match`` the gate compares against the whole licence string and
        ``GPL`` never equals "GNU General Public License v2 or later (GPLv2+)", which is how
        it passed with a GPL package installed.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.license_(cfg)
        flags = recorder.find("pip-licenses").flags
        assert "--partial-match" in flags
        assert "--fail-on=GPL;LGPL;AGPL" in flags
        assert "docutils" in flags

    def test_license_omits_the_ignore_flag_when_nothing_is_exempt(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--ignore-packages`` errors on a bare flag, so it is omitted entirely.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            monkeypatch: pytest's patcher.
        """
        from rhiza_task.spec import REGISTRY

        monkeypatch.delitem(REGISTRY, "marimo")
        python.license_(cfg)
        assert "--ignore-packages" not in recorder.find("pip-licenses").flags


class TestAudit:
    """``audit``: the dependency-advisory scan, outside ``security`` and ``all`` (#244)."""

    def test_exports_the_frozen_lock_then_audits_it(self, cfg: Config, recorder: Recorder) -> None:
        """The lock is what is audited, exported the way ``weekly.yml`` exports it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.audit(cfg)
        export, scan = recorder.calls
        assert export.kind == "uv"
        assert export.args == (
            "export",
            "--frozen",
            "--all-extras",
            "--all-groups",
            "--no-emit-workspace",
            "--no-hashes",
            "--format",
            "requirements-txt",
            "-o",
            python.AUDIT_REQUIREMENTS,
        )
        assert scan.kind == "uvx"
        assert scan.args == ("pip-audit", "-r", python.AUDIT_REQUIREMENTS)
        assert scan.kwargs["python"] == cfg.python_version
        assert (cfg.root / python.AUDIT_REQUIREMENTS).parent.is_dir()

    def test_audits_what_install_selects(self, cfg: Config, recorder: Recorder) -> None:
        """Conflicting extras cannot all be exported, and sync-only flags are refused (#432).

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        flags = ("--extra", "new", "--no-install-project", "--group=docs", "--no-dev")
        python.audit(dataclasses.replace(cfg, uv_sync_args=flags))
        export = recorder.calls[0].args
        assert export[2 : export.index("--no-emit-workspace")] == ("--extra", "new", "--group=docs", "--no-dev")

    def test_is_opt_in(self) -> None:
        """No ``needs``, and not a prerequisite of ``all`` -- so no consumer gate changes."""
        spec = lookup("audit", ["python"])
        assert spec.needs == ()
        assert "audit" not in lookup("all", ["python"]).needs

    def test_skips_without_a_lock(self, cfg: Config) -> None:
        """``--frozen`` has nothing to read without ``uv.lock``, so the task skips.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "uv.lock").unlink(missing_ok=True)
        spec = lookup("audit", ["python"])
        assert [guard.file for guard in spec.guards] == ["uv.lock"]
        with pytest.raises(Skip, match=r"uv\.lock"):
            spec.guards[0].check(cfg.root, cfg.folders)


class TestSecurity:
    """python.mk's ``security``."""

    def test_passes_the_ini_when_it_exists(self, cfg: Config, recorder: Recorder) -> None:
        """The shared scan scope is honoured when the project ships one.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        (cfg.root / ".bandit").write_text("[bandit]\n")
        python.security(cfg)
        assert recorder.find("bandit").flags[-2:] == ["--ini", ".bandit"]

    def test_omits_the_ini_when_absent(self, cfg: Config, recorder: Recorder) -> None:
        """A project with no ``.bandit`` still gets a real scan.

        bandit treats a missing ini as a usage error, so passing the flag unconditionally --
        as python.mk does -- turns a configuration gap into a red security gate.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.security(cfg)
        assert "--ini" not in recorder.find("bandit").flags

    def test_provisions_bandit_at_the_pinned_version(self, cfg: Config, recorder: Recorder) -> None:
        """A bare ``bandit`` let a new minor release's checks redden the gate -- see #242.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.security(cfg)
        assert recorder.find("bandit").kwargs["from_"] == f"bandit{cfg.bandit_version}"
        assert cfg.bandit_version.startswith("==")

    def test_a_consumer_can_move_or_drop_the_pin(self, repo: Path, recorder: Recorder) -> None:
        """The pin is a setting, and an empty value is the bare name again.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
        """
        python.security(Config.load(root=repo, bandit_version=">=1.8"))
        assert recorder.find("bandit").kwargs["from_"] == "bandit>=1.8"
        recorder.calls.clear()
        python.security(Config.load(root=repo, bandit_version=""))
        assert recorder.find("bandit").kwargs["from_"] is None


# Every gate tool jebel-quant/rhiza#2003 pinned: the task, the tool, and its version setting.
PINNED_GATE_TOOLS = [
    ("deps", "deptry", "deptry_version"),
    ("docs-coverage", "interrogate", "interrogate_version"),
    ("license", "pip-licenses", "pip_licenses_version"),
    ("complexity", "radon", "radon_version"),
    ("semgrep", "semgrep", "semgrep_version"),
]


class TestGateToolPins:
    """A gate's verdict must not depend on which tool release was newest that day."""

    @staticmethod
    def _requirement(cfg: Config, recorder: Recorder, name: str, tool: str) -> str:
        """Run a gate and return the requirement its tool was provisioned as.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.

        Returns:
            The ``--with`` or ``--from`` requirement, or the bare tool name when unpinned.
        """
        (cfg.root / ".rhiza").mkdir(exist_ok=True)
        (cfg.root / ".rhiza" / "semgrep.yml").write_text("rules: []\n")
        # The recorder runs no radon, so `complexity` skips for want of a report afterwards.
        with contextlib.suppress(Skip):
            lookup(name, ["python"]).run(cfg)
        call = recorder.find(tool)
        if call.kind == "uvx":
            return str(call.kwargs["from_"] or tool)
        (requirement,) = call.kwargs["withs"]
        return str(requirement)

    @pytest.mark.parametrize(("name", "tool", "setting"), PINNED_GATE_TOOLS)
    def test_the_default_is_an_exact_version(
        self, cfg: Config, recorder: Recorder, name: str, tool: str, setting: str
    ) -> None:
        """Each tool is provisioned at the exact version its setting names.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.
            setting: The setting holding its version.
        """
        version = getattr(cfg, setting)
        assert version.startswith("==")
        assert self._requirement(cfg, recorder, name, tool) == f"{tool}{version}"

    @pytest.mark.parametrize(("name", "tool", "setting"), PINNED_GATE_TOOLS)
    @pytest.mark.parametrize("value", [">=1.0", ""])
    def test_a_consumer_can_move_or_drop_the_pin(
        self, repo: Path, recorder: Recorder, name: str, tool: str, setting: str, value: str
    ) -> None:
        """The pin is a setting, and an empty value is the bare name again.

        Args:
            repo: The repository root.
            recorder: The uv recorder.
            name: The gate.
            tool: The tool it runs.
            setting: The setting holding its version.
            value: The consumer's value.
        """
        cfg = Config.load(root=repo, **{setting: value})
        assert self._requirement(cfg, recorder, name, tool) == f"{tool}{value}"


class TestPythonDocsCoverage:
    """python.mk's ``docs-coverage``."""

    def test_measures_both_folders_the_gate_claims(self, cfg: Config, recorder: Recorder) -> None:
        """Both the source and the test tree are measured, at the default 100% floor.

        The literal is the assertion that making the floor a setting did not move the
        default: a repo configuring nothing is gated exactly as it was before #1654.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.docs_coverage(cfg)
        call = recorder.find("interrogate")
        assert call.flags[:5] == ["-vv", "--fail-under", "100", "--ignore-init-method", "--ignore-magic"]
        assert call.flags[5:] == ["src", "tests"]

    def test_honours_a_configured_floor(self, cfg: Config, recorder: Recorder) -> None:
        """A repo that cannot reach 100 today says so, rather than shadowing the recipe.

        The point of the setting: ``local.mk`` could already override this gate locally and
        was invisible to CI, so the override passed on a laptop and failed on a runner.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        python.docs_coverage(replace(cfg, docs_coverage_fail_under=85))
        assert recorder.find("interrogate").flags[:3] == ["-vv", "--fail-under", "85"]

    def test_omits_a_folder_that_is_not_there(self, cfg: Config, recorder: Recorder) -> None:
        """A repository with no test folder is measured on what it has.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        shutil.rmtree(cfg.root / "tests")
        python.docs_coverage(cfg)
        assert recorder.find("interrogate").flags[5:] == ["src"]


class TestComplexity:
    """The one Python-layer gate with no make ancestor.

    Every other test here asserts the vector and stops, because the vector is the contract.
    This gate reads a *value* back -- radon's per-block numbers -- so ``uvx`` is patched to
    behave like radon and write a report, and the assertions are about the verdict the task
    reaches from it. Same reason ``capture`` is patched for the Go coverage gate.
    """

    @staticmethod
    def _radon(monkeypatch: pytest.MonkeyPatch, payload: object | None) -> list[tuple[str, ...]]:
        """Patch ``uvx`` to write ``payload`` to the file the task's vector names.

        Args:
            monkeypatch: pytest's patcher.
            payload: The object to serialise as radon's report, or None to write nothing --
                which is how a radon that produced no output is simulated.

        Returns:
            The argument vectors the task passed, tool name first, in invocation order.
        """
        seen: list[tuple[str, ...]] = []

        def fake(tool: str, *args: str, cwd: Path, **kwargs: object) -> int:
            """Record the vector and stand in for radon's ``--output-file``.

            Args:
                tool: The tool name.
                *args: Its arguments.
                cwd: Working directory, unused.
                **kwargs: Ignored.

            Returns:
                0, as a successful radon does.
            """
            seen.append((tool, *args))
            if payload is not None:
                Path(args[args.index("--output-file") + 1]).write_text(json.dumps(payload))
            return 0

        monkeypatch.setattr(python, "uvx", fake)
        return seen

    @staticmethod
    def _block(name: str, score: int, line: int = 10, classname: str | None = None) -> dict[str, object]:
        """Build one entry shaped like radon's JSON blocks.

        Args:
            name: The block's own name.
            score: Its cyclomatic complexity.
            line: The line it starts on.
            classname: The owning class, for a method; omitted entirely for a function,
                because radon omits the key rather than setting it to None.

        Returns:
            A block dict.
        """
        block: dict[str, object] = {"type": "function", "complexity": score, "lineno": line, "name": name}
        if classname is not None:
            block["classname"] = classname
        return block

    def test_asks_radon_for_json_in_a_file(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The vector names ``--json`` and an ``--output-file``, so nothing needs a pipe.

        This is the assertion that keeps the gate free of a capturing ``uvx``: a change that
        reached for a pipe instead would have to change this vector.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        seen = self._radon(monkeypatch, {})
        python.complexity(cfg)
        assert seen[0][:5] == ("radon", "cc", "src", "--json", "--output-file")
        assert Path(seen[0][5]) == cfg.root / "_tests" / "complexity.json"

    def test_passes_when_every_block_is_at_or_below_the_ceiling(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The ceiling is inclusive: a block *at* the maximum is not a finding.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("wide", 15), self._block("narrow", 1)]})
        python.complexity(replace(cfg, complexity_max=15))
        assert "no block above the complexity ceiling of 15" in capsys.readouterr().out

    def test_fails_on_a_block_above_the_ceiling(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One block over the line fails the gate and is named with its file and line.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("sprawling", 16, line=42)]})
        with pytest.raises(Failed, match=r"1 block\(s\) above the complexity ceiling of 15"):
            python.complexity(replace(cfg, complexity_max=15))
        assert "src/a.py:42 sprawling: 16" in capsys.readouterr().out

    def test_honours_a_raised_ceiling(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The ceiling is a setting, so a consumer that wants 20 gets 20.

        The gate would be unusable outside this repository otherwise: 15 is a ceiling for a
        codebase that already argues its C blocks in comments.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("sprawling", 18)]})
        python.complexity(replace(cfg, complexity_max=20))

    def test_reports_a_method_by_its_qualified_name(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A method reads as ``Class.method``, which is how radon's own text output reads.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/a.py": [self._block("check", 20, line=7, classname="Guard")]})
        with pytest.raises(Failed):
            python.complexity(cfg)
        assert "src/a.py:7 Guard.check: 20" in capsys.readouterr().out

    def test_orders_the_worst_block_first(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Findings are ordered by complexity, then by label, so the output is diffable.

        The tie-break matters: dict order follows radon's file walk, so without it the same
        two findings could swap places between runs and read as a change.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(
            monkeypatch,
            {
                "src/b.py": [self._block("tie", 17)],
                "src/a.py": [self._block("worst", 30), self._block("tie", 17)],
            },
        )
        with pytest.raises(Failed, match="3 block"):
            python.complexity(cfg)
        lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("src/")]
        assert [line.rsplit(": ", 1)[1] for line in lines] == ["30", "17", "17"]
        assert lines[1].startswith("src/a.py")

    def test_skips_a_file_radon_could_not_parse(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unparseable file is an error dict, not a list, and is not this gate's finding.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._radon(monkeypatch, {"src/broken.py": {"error": "invalid syntax"}})
        python.complexity(cfg)
        assert "no block above the complexity ceiling" in capsys.readouterr().out

    def test_skips_when_radon_wrote_no_report(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Nothing measured is a skip, not a pass -- ``--strict`` is what promotes it.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._radon(monkeypatch, None)
        with pytest.raises(Skip, match="radon wrote no report"):
            python.complexity(cfg)

    def test_discards_a_report_left_by_an_earlier_run(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A stale report is removed before radon runs, so it cannot be read as this verdict.

        Reaching Skip rather than Failed is the assertion: the pre-written report says a
        block scores 99, and a gate that re-read it would fail instead.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        stale = cfg.root / "_tests" / "complexity.json"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text(json.dumps({"src/a.py": [self._block("sprawling", 99)]}))

        self._radon(monkeypatch, None)
        with pytest.raises(Skip):
            python.complexity(cfg)

    def test_complexity_counts_the_files_radon_scored(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A file radon could not parse is reported as an error dict, and is not counted.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        payload = {"src/a.py": [], "src/b.py": [], "src/broken.py": {"error": "invalid syntax"}}
        self._radon(monkeypatch, payload)
        assert python.complexity(cfg) == Measured(2, "file")


# The six gates that read `source_folder` as a tree of Python (#236). `coverage` is not in the
# issue's table, but `--cov=<source_folder>` over a Python-free folder is the same hole.
# Each maps to the tool its body would start, so a test can assert the body never ran.
SOURCE_FOLDER_GATES = {
    "typecheck": "ty",
    "security": "bandit",
    "docs-coverage": "interrogate",
    "complexity": "radon",
    "coverage": "pytest",
    "semgrep": "semgrep",
}


class TestSourceFolderGuards:
    """A ``source_folder`` holding no Python is a skip, so ``--strict`` can fail on it (#236).

    A folder-only guard was satisfied by an empty scaffold or a mistyped setting, and the
    gate then ran against nothing and reported ``ok`` -- a success, which ``--strict`` has no
    way to reject. The glob turns that run into a skip, which it does.
    """

    @staticmethod
    def _empty_source(cfg: Config) -> Config:
        """Strip every ``*.py`` from the fixture's source folder, leaving the folder itself.

        Args:
            cfg: The resolved config.

        Returns:
            A strict config over the same root.
        """
        for module in cfg.path("source_folder").rglob("*.py"):
            module.unlink()
        (cfg.path("source_folder") / "README.md").write_text("no code here\n")
        return Config.load(root=cfg.root, strict=True)

    @pytest.mark.parametrize("name", SOURCE_FOLDER_GATES)
    def test_guard_requires_python_below_the_source_folder(self, cfg: Config, name: str) -> None:
        """The guard names the glob, not only the folder.

        Args:
            cfg: The resolved config.
            name: The gate under test.
        """
        spec = lookup(name, ["python"])
        assert any(g.folder == "source_folder" and g.glob == "*.py" for g in spec.guards)

    @pytest.mark.parametrize("name", SOURCE_FOLDER_GATES)
    def test_python_free_source_folder_fails_under_strict(self, cfg: Config, recorder: Recorder, name: str) -> None:
        """An existing but Python-free ``source_folder`` skips, and ``--strict`` fails it.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, so ``install`` runs no real uv.
            name: The gate under test.
        """
        state = run([name], self._empty_source(cfg))
        (result,) = (r for r in state.results if r.name == name)
        assert result.status is Status.FAILED
        assert result.detail == "skipped under --strict: no *.py below 'src'"
        assert SOURCE_FOLDER_GATES[name] not in recorder.tools()

    def test_a_nested_module_satisfies_the_guard(self, cfg: Config) -> None:
        """``Guard.check`` matches with ``rglob``, so a package below ``src/`` counts.

        Args:
            cfg: The resolved config.
        """
        self._empty_source(cfg)
        (cfg.path("source_folder") / "pkg").mkdir()
        (cfg.path("source_folder") / "pkg" / "mod.py").touch()
        quality.PYTHON_SOURCE.check(cfg.root, cfg.folders)
