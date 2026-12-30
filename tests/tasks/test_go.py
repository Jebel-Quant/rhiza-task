"""The tasks in ``rhiza_task.tasks.go``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Measured
from rhiza_task.tasks import (
    go,
)
from rhiza_task.tasks import go as go_tasks

from ..conftest import Recorder


def _profile(module: Path, *blocks: str) -> None:
    """Write the coverage profile ``go test -coverprofile`` would.

    Args:
        module: A Go module root.
        *blocks: Its lines after the mode: position, statements, runs.
    """
    (module / "_tests").mkdir(exist_ok=True)
    (module / go_tasks.COVERAGE_PROFILE).write_text("\n".join(("mode: atomic", *blocks)) + "\n")


class TestGoGates:
    """go.mk's recipes, as argument vectors."""

    def test_install_downloads_the_module(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``go mod download``, and no rustup analogue: go.mod pins its own toolchain.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: True)
        go_tasks.install(Config.load(root=module))
        assert recorder.find("go").flags == ["mod", "download"]

    def test_test_runs_with_the_race_detector(self, module: Path, recorder: Recorder) -> None:
        """``-race -shuffle=on`` is go.mk's default, and a setting rather than a literal.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.test(Config.load(root=module))
        assert recorder.find("go").flags == ["test", "./...", "-race", "-shuffle=on"]

    def test_licence_ignores_the_module_itself(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without ``--ignore $(go list -m)`` the gate fails a fresh project on itself.

        Found by rhiza's e2e suite rather than by a dry run: go-licenses walks the
        project's own packages alongside its dependencies, and a freshly synced project has
        no LICENSE of its own.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "example.com/demo")
        monkeypatch.setattr(go_tasks.shutil, "which", lambda _: None)
        go_tasks.license_(Config.load(root=module))
        call = recorder.calls[-1]
        assert call.tool.endswith("go-licenses")
        assert call.flags == ["check", "./...", "--ignore", "example.com/demo"]

    def test_licence_ignores_every_module_of_a_workspace(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """In a ``go.work`` workspace ``go list -m`` prints one module per line (#422).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "example.com/a\nexample.com/b")
        go_tasks.license_(Config.load(root=module))
        assert recorder.calls[-1].flags[-2:] == ["--ignore", "example.com/a,example.com/b"]

    def test_licence_warns_rather_than_guessing(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unreadable module path is reported; the gate still runs.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "capture", lambda *a, **k: "")
        go_tasks.license_(Config.load(root=module))
        assert "could not read the module path" in capsys.readouterr().out
        assert recorder.calls[-1].flags == ["check", "./..."]

    def test_coverage_converts_and_enforces_the_floor(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The profile is measured, converted to Cobertura, and checked against the floor.

        ``go test`` has no ``--fail-under``, so the total is added up from the profile.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 934 1", "demo/a.go:6.1,7.2 66 0")
        go_tasks.coverage(Config.load(root=module, coverage_fail_under=90))
        measure = recorder.calls[0].flags
        assert measure[:4] == ["test", "./...", "-covermode=atomic", "-coverprofile=_tests/coverage.out"]
        assert recorder.calls[1].flags == [
            "tool",
            "cover",
            "-html=_tests/coverage.out",
            "-o",
            "_tests/html-coverage/index.html",
        ]
        assert "93.4%" in capsys.readouterr().out

    def test_coverage_returns_the_files_the_cobertura_report_lists(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The converted report is counted once the floor is met.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """

        def convert(cfg: Config, profile: Path, target: Path) -> None:
            """Write the Cobertura XML gocover-cobertura would.

            Args:
                cfg: Unused.
                profile: Unused.
                target: Where to write it.
            """
            target.write_text('<class name="m" filename="m.go"/><class name="n" filename="n.go"/>')

        monkeypatch.setattr(go_tasks, "_cobertura", convert)
        _profile(module, "demo/m.go:3.1,5.2 1 1")
        assert go_tasks.coverage(Config.load(root=module)) == Measured(2, "file")

    def test_coverage_below_the_floor_fails(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A measured number below the floor is a red gate, as it is in the other layers.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 41 1", "demo/a.go:6.1,7.2 59 0")
        with pytest.raises(Failed, match="below the 90% floor"):
            go_tasks.coverage(Config.load(root=module, coverage_fail_under=90))

    @pytest.mark.parametrize(
        ("blocks", "total"),
        [
            pytest.param(("a.go:1.1,2.2 2503 1", "a.go:3.1,4.2 1 0"), 100 * 2503 / 2504, id="not rounded"),
            pytest.param(("a.go:1.1,2.2 3 1", "a.go:1.1,2.2 3 0", "b.go:1.1,2.2 1 0"), 75.0, id="block listed twice"),
            pytest.param((), 0.0, id="no statements"),
        ],
    )
    def test_the_total_is_exact(self, module: Path, blocks: tuple[str, ...], total: float) -> None:
        """``go tool cover`` rounds to one decimal, which let 99.96 pass a floor of 100 (#403).

        Args:
            module: A Go module root.
            blocks: The profile's blocks.
            total: The percentage they add up to.
        """
        _profile(module, *blocks)
        assert go_tasks._total_coverage(module / go_tasks.COVERAGE_PROFILE) == total

    def test_a_near_miss_is_not_reported_as_the_floor(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The message is rounded down, so it never says that 100.0% is below 100%.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "a.go:1.1,2.2 2503 1", "a.go:3.1,4.2 1 0")
        with pytest.raises(Failed, match=r"coverage 99\.9% is below the 100% floor"):
            go_tasks.coverage(Config.load(root=module, coverage_fail_under=100))

    def test_an_unreadable_total_fails(self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
        """No total means the floor cannot be checked, which is not a pass (#465).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        with pytest.raises(Failed, match=r"could not read a total from _tests/coverage\.out"):
            go_tasks.coverage(Config.load(root=module))

    def test_a_malformed_total_reads_as_no_total(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A profile whose numbers will not parse is the same miss as no profile.

        Guessing a number would be worse than failing.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "_cobertura", lambda *a: None)
        _profile(module, "demo/a.go:3.1,5.2 - 1")
        with pytest.raises(Failed, match="so the floor cannot be checked"):
            go_tasks.coverage(Config.load(root=module))

    def test_the_cobertura_conversion_is_a_pipe(self, module: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """gocover-cobertura reads stdin and writes stdout, and still runs without a shell.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        seen: dict[str, object] = {}

        def fake_call(argv: list[str], **kwargs: object) -> int:
            """Record the conversion invocation.

            Args:
                argv: The argument vector.
                **kwargs: The redirection handles.

            Returns:
                Zero.
            """
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return 0

        monkeypatch.setattr(go_tasks.subprocess, "call", fake_call)
        reports = module / "_tests"
        reports.mkdir()
        (reports / "coverage.out").write_text("mode: atomic\n")
        go_tasks._cobertura(Config.load(root=module), reports / "coverage.out", reports / "coverage.xml")
        assert seen["argv"][0].endswith("gocover-cobertura")
        assert seen["kwargs"]["stdin"].name.endswith("coverage.out")
        assert (reports / "coverage.xml").is_file()

    def test_deps_needs_no_tool_at_all(self, module: Path, recorder: Recorder) -> None:
        """``go mod tidy -diff`` is both halves of deptry's job in one command.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.deps(Config.load(root=module))
        assert recorder.find("go").flags == ["mod", "tidy", "-diff"]

    def test_go_tools_installs_into_the_repository(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GOBIN is the repo's ``bin/``, so a gate never depends on a global GOPATH.

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        go_tasks.go_tools(Config.load(root=module))
        asked, *installs = recorder.calls
        assert asked.flags == ["version", "-m", str(module / "bin")]
        assert [c.flags for c in installs] == [["install", spec] for spec in go_tasks.GO_TOOLS]
        assert all(c.kwargs["env"] == {"GOBIN": str(module / "bin")} for c in installs)

    @pytest.mark.parametrize("spec", go_tasks.GO_TOOLS)
    def test_go_tools_are_pinned(self, spec: str) -> None:
        """``@latest`` lets a tool release change a gate without a commit (jebel-quant/rhiza#2029).

        Args:
            spec: One ``go install`` argument.
        """
        assert re.fullmatch(r"[^@]+@v\d+\.\d+\.\d+", spec)

    def test_go_tools_replaces_another_version_and_skips_a_match(self, module: Path, recorder: Recorder) -> None:
        """A checkout kept the old version of a tool after its pin changed (#474).

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        outdated, *current = go_tasks.GO_TOOLS
        built = [f"{outdated.split('@')[0]}@v0.0.1", *current]
        recorder.outputs = ["\n".join(self.version_report(spec) for spec in built)]
        go_tasks.go_tools(Config.load(root=module))
        assert [c.flags for c in recorder.calls[1:]] == [["install", outdated]]

    @staticmethod
    def version_report(spec: str) -> str:
        """Return what ``go version -m`` prints for one binary, cut to its first lines.

        Args:
            spec: The ``package@version`` it was built from.

        Returns:
            The lines, with a dependency whose version is not the tool's.
        """
        package, version = spec.split("@")
        return (
            f"bin/tool: go1.26.5\n\tpath\t{package}\n\tmod\tthe.module\t{version}\th1:x=\n"
            "\tdep\ta.b/other\tv9.9.9\th1:y=\n\tbuild\t-compiler=gc"
        )

    def test_the_go_tools_are_the_ones_the_gates_run(self) -> None:
        """The list is read from a file now, so an entry lost there has to fail here."""
        assert {spec.split("@")[0] for spec in go_tasks.GO_TOOLS} == {
            "github.com/CycloneDX/cyclonedx-gomod/cmd/cyclonedx-gomod",
            "github.com/boumenot/gocover-cobertura",
            "github.com/fzipp/gocyclo/cmd/gocyclo",
            "github.com/golangci/golangci-lint/v2/cmd/golangci-lint",
            "github.com/google/go-licenses/v2",
            "github.com/mgechev/revive",
            "golang.org/x/vuln/cmd/govulncheck",
        }

    def test_a_tool_takes_the_version_of_the_module_that_holds_it(self) -> None:
        """The longest module path wins, and a shared prefix is not containment."""
        manifest = (
            "module x\n\ntool (\n\ta.b/c/v2/cmd/t\n)\n\n"
            "require (\n\ta.b/c v1.0.0\n\ta.b/c/v2 v2.3.4 // indirect\n\ta.b/c/v2/cmd/tt v9.9.9\n)\n"
        )
        assert go_tasks._pinned_tools(manifest) == ("a.b/c/v2/cmd/t@v2.3.4",)

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [("module x\n", "no tool block"), ("tool (\n\ta.b/c\n)\n", "no required module provides a.b/c")],
    )
    def test_an_unreadable_tools_module_is_an_error(self, manifest: str, message: str) -> None:
        """An empty list would install nothing and leave each gate to fail on a missing binary.

        Args:
            manifest: A ``go.mod`` that pins no tool.
            message: What the error says.
        """
        with pytest.raises(ValueError, match=message):
            go_tasks._pinned_tools(manifest)

    def test_dependabot_watches_the_go_tools(self) -> None:
        """The ``go.mod`` exists for dependabot, so a moved file must move there too."""
        root = Path(__file__).resolve().parents[2]
        config = (root / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        folder = go_tasks.GO_TOOLS_MODULE.resolve().parent.relative_to(root).as_posix()
        assert f"package-ecosystem: gomod\n    directory: /{folder}\n" in config

    def test_the_pinned_tool_runs_whatever_is_on_path(
        self, module: Path, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tool of the same name on PATH may be any version, so ``bin/`` wins (#434).

        Args:
            module: A Go module root.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks.shutil, "which", lambda name: f"/usr/local/bin/{name}")
        go_tasks.security(Config.load(root=module))
        assert recorder.calls[-1].tool == str(module / "bin" / "govulncheck")

    def test_install_without_go_says_where_to_get_it(self, module: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A missing toolchain is a failure with an address, as the Rust layer does it.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: False)
        with pytest.raises(Failed, match=r"go\.dev"):
            go_tasks.install(Config.load(root=module))

    def test_install_warns_when_there_is_no_module_file(
        self,
        tmp_path: Path,
        recorder: Recorder,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """No go.mod means nothing to download -- a warning, not a download of nothing.

        Args:
            tmp_path: An empty directory pinned to the Go layer.
            recorder: The command recorder.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(go_tasks, "have", lambda _: True)
        go_tasks.install(Config.load(root=tmp_path, layers=("go",)))
        assert "no go.mod" in capsys.readouterr().out
        assert recorder.calls == []

    def test_typecheck_vets_then_lints(self, module: Path, recorder: Recorder) -> None:
        """The compiler already type-checks, so this layer's ``typecheck`` is vet plus lint.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.typecheck(Config.load(root=module))
        assert [(c.tool, c.flags) for c in recorder.calls] == [
            ("go", ["vet", "./..."]),
            (str(module / "bin" / "golangci-lint"), ["run"]),
        ]

    def test_typecheck_passes_the_configured_go_flags(self, module: Path, recorder: Recorder) -> None:
        """``go_flags`` reaches vet, before the pattern that ends its flags (#342).

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.typecheck(Config.load(root=module, go_flags=("-tags=integration",)))
        assert recorder.find("go").flags == ["vet", "-tags=integration", "./..."]

    def test_docs_coverage_sets_the_exit_status(self, module: Path, recorder: Recorder) -> None:
        """Undocumented exports are revive's job, and ``-set_exit_status`` makes it a gate.

        Without that flag revive prints its findings and exits 0, which is a report rather
        than a gate.

        Args:
            module: A Go module root.
            recorder: The command recorder.
        """
        go_tasks.docs_coverage(Config.load(root=module))
        assert recorder.calls[-1].flags == ["-config", "revive.toml", "-set_exit_status", "./..."]

    def test_a_failed_cobertura_conversion_propagates_its_status(
        self, module: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The one recipe that needs a pipe still reports the converter's own status.

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """
        reports = module / "_tests"
        reports.mkdir()
        profile = reports / "coverage.out"
        profile.write_text("mode: atomic\n")

        monkeypatch.setattr(go_tasks.shutil, "which", lambda name: f"/usr/local/bin/{name}")
        monkeypatch.setattr(go_tasks.subprocess, "call", lambda *a, **k: 2)
        with pytest.raises(Failed, match="gocover-cobertura failed") as excinfo:
            go_tasks._cobertura(Config.load(root=module), profile, reports / "coverage.xml")
        assert excinfo.value.code == 2

    def test_a_converter_that_cannot_be_started_is_a_failure(
        self, module: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One built for another machine, say, and left in ``bin/`` (#491).

        Args:
            module: A Go module root.
            monkeypatch: pytest's patcher.
        """

        def refuse(*_args: object, **_kwargs: object) -> None:
            """Stand in for the system refusing to run a file.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError(13, "Permission denied")

        profile = module / "coverage.out"
        profile.write_text("mode: atomic\n")
        monkeypatch.setattr(go_tasks.subprocess, "call", refuse)
        with pytest.raises(Failed, match=r"^gocover-cobertura cannot be started: ") as excinfo:
            go_tasks._cobertura(Config.load(root=module), profile, module / "coverage.xml")
        assert excinfo.value.code == 126


def test_go_coverage_exactly_at_the_floor_passes(
    cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The floor is the lowest passing figure, so 100% passes a floor of 100.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setattr(go, "_cobertura", lambda *_: None)
    monkeypatch.setattr(go, "_total_coverage", lambda _: float(cfg.coverage_fail_under))
    go.coverage(cfg)
    assert f"(floor: {cfg.coverage_fail_under}%)" in capsys.readouterr().out.splitlines()[-1]
