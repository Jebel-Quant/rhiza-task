"""Every registered task, against a tool that is missing or broken, fails, or writes nothing or nonsense.

A task that calls a tool and then reads what it should have written has three ways to meet a
file that is not there, and each used to be found one task at a time (#374, #383, #417). The
cases below come from the registry, so a new task gets them all without anyone adding it.

The real ``uv.py`` runs here, unlike in the rest of the suite. Only :mod:`subprocess` is
replaced, so the message for a missing program is the one a user sees.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task import cli
from rhiza_task.config import Config
from rhiza_task.spec import REGISTRY, Failed, Skip
from rhiza_task.tasks.python import MINIMAL_WITHS, PYTEST_WITHS

cli.load_tasks()
KEYS = sorted(REGISTRY)

FILES = {
    "pyproject.toml": '[project]\nname = "demo"\nversion = "0.1.0"\n',
    "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
    "go.mod": "module example.org/demo\n\ngo 1.24\n",
    "main.go": "package main\n\nfunc main() {}\n",
    "src/lib.rs": "/// One.\npub fn one() -> u8 { 1 }\n",
    "src/demo/__init__.py": '"""Demo."""\n',
    "tests/test_demo.py": "def test_demo():\n    assert True\n",
    "tests/test_rhiza_imports.py": "def test_imports():\n    import demo\n",
    "tests/benchmarks/test_speed.py": "def test_speed():\n    assert True\n",
    "tests/stress/test_load.py": "def test_load():\n    assert True\n",
    "docs/index.md": "# Demo\n\n```bash\nls\n```\n\n```yaml\na: 1\n```\n",
    "docs/notebooks/demo.py": "import marimo\n",
    "docs/paper/main.tex": "\\documentclass{article}\n",
    "docs/paper/paper.md": "# Paper\n",
    "docker/Dockerfile": "FROM scratch\n",
    "mkdocs.yml": "site_name: demo\nnav:\n  - Home: index.md\n",
    "PRESENTATION.md": "# Slides\n",
    "README.md": "# Demo\n",
    "LICENSE": "MIT\n",
    "uv.lock": "version = 1\n",
    ".pre-commit-config.yaml": "repos: []\n",
    ".rhiza/semgrep.yml": "rules: []\n",
    ".rhiza/template.yml": "repository: example/template\nref: v1.0.0\n",
    "local-setup.sh": "#!/bin/sh\n",
}
"""A project with a subject for every task, so that no guard hides a body."""

UNPINNED = {
    "pytest": "the project's own version wins; a floor would only repeat PYTEST_WITHS",
    "pytest-html": "a report for a person to read, which no gate parses",
    "hypothesis": "the project declares it; the injection is for one that forgot",
    "pyyaml": "parses fences, and the YAML it reads has not changed in years",
    "mkdocstrings[python]": "the default of `mkdocs_extra_packages`, which a project can pin",
    "marimo": "the notebook's own header names its version",
    "prek": "runs hooks whose versions are pinned in the project's config",
    "pip-audit": "an old one misses advisories, so the newest is the safe choice",
}
"""Tools provisioned without a version, and why each may be."""

NONSENSE = {"garbled": b"nonsense {<\n", "undecodable": b"\xff\xfe\x00nonsense\n"}
"""What a tool writes in the two modes that produce a report nobody can read."""

REPORT = re.compile(r"((?<!\w)[A-Za-z]:)?[\w./\\~-]+\.(xml|json|out|txt)$")
"""The end of an argument that names a file to write, as in ``--cov-report=xml:_tests/a.xml``.

A single letter before the colon is a Windows drive, and part of the path.
"""

FLOORS = {*PYTEST_WITHS, *MINIMAL_WITHS}
"""The ranges that are meant: ``test-lowest`` and ``test-minimal`` need a minimum, not a pin."""


class Tools:
    """A stand-in for :mod:`subprocess` that behaves in one of seven ways.

    Attributes:
        mode: ``missing``, ``unstartable``, ``failing``, ``silent``, or ``building``, which is ``silent`` except
            that the site builder writes a page, so that ``book`` goes on to its badge.
            In a mode of :data:`NONSENSE` it succeeds, and that is all it says and writes.
        argvs: Every command asked for.
        wrote: The reports it wrote nonsense to.
    """

    def __init__(self, mode: str) -> None:
        """Remember how to behave.

        Args:
            mode: One of the seven above.
        """
        self.mode = mode
        self.argvs: list[list[str]] = []
        self.wrote: set[Path] = set()

    def run(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[object]:
        """Answer as a tool in this mode would.

        Args:
            argv: The command.
            **kwargs: Read only to answer in text or in bytes.

        Returns:
            A finished process, with no output unless it is nonsense.

        Raises:
            FileNotFoundError: When the tool is missing.
            PermissionError: When it is there and cannot be started.
        """
        self.argvs.append([str(arg) for arg in argv])
        if self.mode == "missing":
            raise FileNotFoundError(argv[0])
        if self.mode == "unstartable":
            raise PermissionError(13, "Permission denied", str(argv[0]))
        if self.mode == "building" and any(str(arg).startswith("zensical") for arg in argv):
            site = Path(str(kwargs["cwd"])) / Config().book_output
            site.mkdir()
            (site / "index.html").write_text("<p>Demo</p>", encoding="utf-8")
        said = NONSENSE.get(self.mode, b"")
        for name in [found[0] for arg in argv if said and (found := REPORT.search(str(arg)))]:
            report = Path(str(kwargs["cwd"])) / name
            if not report.exists():  # one that does is an input
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_bytes(said)
                self.wrote.add(report)
        output: object = said.decode(errors="replace") if kwargs.get("text") or kwargs.get("encoding") else said
        return subprocess.CompletedProcess(argv, int(self.mode == "failing"), output, output)

    def call(self, argv: list[str], **kwargs: object) -> int:
        """Answer with the status alone.

        Args:
            argv: The command.
            **kwargs: Passed on.

        Returns:
            The exit status.
        """
        return self.run(argv, **kwargs).returncode


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write :data:`FILES`, with the release tasks' inputs in the environment.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's patcher.

    Returns:
        The project's root.
    """
    for name, text in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (tmp_path / "local-setup.sh").chmod(0o755)
    # `update` keeps a clone in the user's cache, and no test may reach the real one.
    for name in ("HOME", "USERPROFILE", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.delenv("RHIZA_CLAUDE_DIR", raising=False)
    for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    return tmp_path


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Tools]:
    """Replace every process start.

    Args:
        monkeypatch: pytest's patcher.

    Returns:
        A function that installs the stand-in for one mode.
    """

    def install(mode: str) -> Tools:
        """Install it.

        Args:
            mode: One of the modes of :class:`Tools`.

        Returns:
            The stand-in, for its record of commands.
        """
        tools = Tools(mode)
        monkeypatch.setattr(subprocess, "run", tools.run)
        monkeypatch.setattr(subprocess, "call", tools.call)
        monkeypatch.setattr(shutil, "which", lambda name, *_, **__: None if mode == "missing" else f"/tools/{name}")
        return tools

    return install


def outcome(key: str, root: Path) -> str | None:
    """Run one task's guards and body, without its prerequisites.

    Args:
        key: The registry key.
        root: The project.

    Returns:
        The message it stopped with, or None when it finished. A count of zero is a message,
        because the runner makes it a skip. Any exception other than the two a task may raise
        is left to fail the test.
    """
    spec = REGISTRY[key]
    cfg = Config.load(root=root)
    try:
        for guard in spec.guards:
            guard.check(cfg.root, cfg.folders)
        measured = spec.run(cfg)
    except (Skip, Failed) as stopped:
        return str(stopped)
    return f"measured {measured}" if measured is not None and measured.count == 0 else None


@pytest.mark.parametrize("mode", ["missing", "unstartable", "failing", "silent", *NONSENSE])
@pytest.mark.parametrize("key", KEYS)
def test_a_task_never_ends_in_a_traceback(key: str, mode: str, project: Path, broken: Callable[[str], Tools]) -> None:
    """Whatever its tool does, a task finishes, skips or fails, and says why.

    Twice, because the second run meets the folders and the half-written state of the first.

    Args:
        key: The registry key.
        mode: What the tool does.
        project: The project to run in.
        broken: Installs the tool.
    """
    broken(mode)
    for _ in range(2):
        message = outcome(key, project)
        assert message is None or message.strip()


@pytest.mark.parametrize(
    ("argument", "path"),
    [
        ("--cov-report=xml:_tests/a.xml", "_tests/a.xml"),
        ("-coverprofile=_tests/coverage.out", "_tests/coverage.out"),
        ("/home/x-1/_tests/a.json", "/home/x-1/_tests/a.json"),
        (r"C:\Users\RUNNER~1\_tests\a.json", r"C:\Users\RUNNER~1\_tests\a.json"),
        (r"--junitxml=D:\a\_tests\a.xml", r"D:\a\_tests\a.xml"),
    ],
)
def test_the_path_of_a_report_is_read_on_every_system(argument: str, path: str) -> None:
    """The nonsense went to the wrong place on Windows, where a path has a drive.

    Args:
        argument: What a tool is given.
        path: The file it names.
    """
    found = REPORT.search(argument)
    assert found
    assert found[0] == path


@pytest.mark.parametrize("mode", NONSENSE)
def test_a_report_nobody_can_read_is_not_a_pass(
    mode: str, project: Path, broken: Callable[[str], Tools], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gate that counts from a report does not end ``ok`` when the report is nonsense (#465).

    Which gates those are is seen rather than listed: the ones that open what the tool wrote.

    Args:
        mode: What the tool writes.
        project: The project to run in.
        broken: Installs the tool.
        monkeypatch: pytest's patcher.
    """
    opened: set[Path] = set()
    real = Path.read_text

    def spy(self: Path, *args: str, **kwargs: str) -> str:
        """Note the file, then read it.

        Args:
            self: The file.
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            Its text.
        """
        opened.add(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    readers, passed = set(), set()
    for key in KEYS:
        for report in ("_tests", "sbom.cdx.json", "sbom.cdx.xml"):
            shutil.rmtree(project / report, ignore_errors=True)
            (project / report).unlink(missing_ok=True)
        opened.clear()
        tools = broken(mode)
        message = outcome(key, project)
        if tools.wrote & opened:
            readers.add(key)
            if message is None:
                passed.add(key)
    assert {"python:test", "python:complexity", "rust:coverage", "go:coverage", "go:sbom"} <= readers, "it sees too few"
    assert passed == set()


def test_every_provisioned_tool_has_a_version(project: Path, broken: Callable[[str], Tools]) -> None:
    """A tool with no version changes under a pinned ``rhiza-task`` (#313, #370).

    So does one with a range, which this accepted until #484.

    Args:
        project: The project to run in.
        broken: Installs the tools.
    """
    tools = broken("building")
    (project / "_tests").mkdir()
    (project / "_tests" / "coverage.xml").write_text("<coverage/>", encoding="utf-8")
    for key in KEYS:
        outcome(key, project)
    asked = set()
    for argv in tools.argvs:
        name = Path(argv[0]).name
        asked |= {argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg in {"--with", "--from"}}
        if name == "uvx" and "--from" not in argv:
            rest = argv[1:]
            while rest[0] in {"-p", "--with"}:
                rest = rest[2:]
            asked.add(rest[0])
        if name == "go" and argv[1:2] == ["install"]:
            asked |= {arg for arg in argv[2:] if "/" in arg and "." in arg.split("/")[0]}
    assert {"prek", "radon==6.0.1"} <= asked, "the scan no longer sees the commands"
    assert any(name.startswith("genbadge") for name in asked), "book no longer reaches its badge"
    floating = {name for name in asked - FLOORS if not re.search(r"(==|@)v?\d[\w.+-]*$", name)}
    assert floating == set(UNPINNED), "pin it, give it a setting, or add it to UNPINNED with a reason"
