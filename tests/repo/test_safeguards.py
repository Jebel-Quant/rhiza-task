"""The safeguards themselves are still in place, and still as strict (#445).

A gate reports what it finds under its own settings, so it stays green when the settings are
loosened: a floor lowered, a rule family dropped, a step deleted from CI. These tests fail
instead. **A failure here is not a bug report.** Loosening one can be right; it is then a
decision, made by changing the expected value in the same commit and saying why.
"""

from __future__ import annotations

import io
import re
import runpy
import tokenize
import tomllib
from fnmatch import fnmatch
from pathlib import Path

import pytest

from rhiza_task.config import Config, rhiza_checks_for
from rhiza_task.tasks.doctor import TOOLS
from rhiza_task.tasks.menu import pages_outside
from rhiza_task.tasks.python import CYCLONEDX_PY

ROOT = Path(__file__).resolve().parents[2]
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
HOOKS = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
MANIFEST = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
RUFF = tomllib.loads((ROOT / "ruff.toml").read_text(encoding="utf-8"))["lint"]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))

PYTHON_FILES = [
    path
    for folder in ("src", "tests", "integration", ".github")
    for path in sorted((ROOT / folder).rglob("*.py"))
    if "fixtures" not in path.parts
]

RUFF_FAMILIES = {"A", "ANN001", "ANN2", "ARG", "B", "BLE", "C4", "D", "D105", "D107", "E", "F", "I", "ICN", "N", "PIE"}
RUFF_FAMILIES |= {"PT", "RUF", "S", "SIM", "TRY", "UP", "W"}
"""What ruff checks today. Adding a family needs no change here."""

UNPINNED_IN_CI = {"pip-audit"}
"""Tools a workflow runs in the newest version: an old pip-audit misses advisories."""


def settings() -> Config:
    """Load this repository's own settings.

    Returns:
        The resolved config.
    """
    return Config.load(root=ROOT)


def comments(path: Path) -> list[str]:
    """List a module's comments, so that a string mentioning a marker does not count.

    Args:
        path: The module.

    Returns:
        One entry per comment.
    """
    tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
    return [token.string for token in tokens if token.type == tokenize.COMMENT]


def job(workflow: str, name: str) -> str:
    """Cut one job out of a workflow, without its comments.

    Args:
        workflow: The workflow's text.
        name: The job's key.

    Returns:
        The job's lines.
    """
    body = re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:|\Z)", workflow, re.MULTILINE | re.DOTALL)
    assert body, f"no job {name}"
    return "\n".join(line for line in body[1].splitlines() if not line.lstrip().startswith("#"))


def test_the_limits_are_as_strict_as_they_were() -> None:
    """The figures the gates compare with, and what they measure."""
    cfg = settings()
    ceiling = runpy.run_path(str(ROOT / ".github" / "scripts" / "accumulation_ceiling.py"))
    assert cfg.coverage_fail_under == 100
    assert cfg.docs_coverage_fail_under == 100
    assert cfg.complexity_max <= 15
    assert (ceiling["CEILING"], ceiling["HARD"]) == (6, 6)
    assert cfg.typechecker == "both"
    assert ".github/scripts" in cfg.source_folders
    counted = re.search(r"radon@\S+ cc (.+?) --json", CI)
    assert counted
    assert counted[1].split() == [*cfg.source_folders]


def test_the_layout_opt_out_leans_on_a_full_coverage_floor() -> None:
    """The opt-out's reason is the floor, so the two change together (see CLAUDE.md)."""
    layout = MANIFEST["tool"]["check_test_layout"]
    assert layout["enforce"] or (settings().coverage_fail_under == 100 and "100" in layout["reason"])


def test_ruff_still_checks_every_family() -> None:
    """Dropping a family turns no build red by itself."""
    assert RUFF_FAMILIES - {*RUFF["select"], *RUFF["extend-select"]} == set()


def test_every_ruff_exception_still_matches_a_file() -> None:
    """An exception for files that are gone waits for the next file of that name."""
    files = [path.relative_to(ROOT).as_posix() for path in PYTHON_FILES]
    files += [path.relative_to(ROOT).as_posix() for path in (ROOT / "integration").rglob("*.py")]
    unused = [
        pattern
        for pattern in RUFF["per-file-ignores"]
        if not any(fnmatch(name, pattern.replace("**/", "*")) for name in files)
    ]
    assert unused == []


def loose_suppressions(comment: str) -> bool:
    """Say whether a comment silences a checker without saying which finding.

    Args:
        comment: The comment, from its ``#``.

    Returns:
        True when a marker names no rule, or a coverage exclusion gives no reason.
    """
    named = {
        r"\bnoqa\b": r"\bnoqa: ?[A-Z]+\d+",
        r"\bnosec\b": r"\bnosec B\d{3}",
        r"\btype: ignore": r"\btype: ignore\[[\w-]+\]",
        r"\bty: ignore": r"\bty: ignore\[[\w-]+\]",
        r"\bpragma: no cover": r"\bpragma: no cover - \w",
    }
    start = re.compile(r"#\s*(noqa|nosec|type: ignore|ty: ignore|pragma: no cover)")
    return bool(start.search(comment)) and any(
        re.search(marker, comment) and not re.search(precise, comment) for marker, precise in named.items()
    )


def test_every_suppression_names_what_it_suppresses() -> None:
    """A bare marker hides the next finding on its line as well as this one."""
    loose = [
        f"{path.relative_to(ROOT).as_posix()}: {comment}"
        for path in PYTHON_FILES
        for comment in comments(path)
        if loose_suppressions(comment)
    ]
    assert loose == []


@pytest.mark.parametrize(
    ("comment", "loose"),
    [
        ("# noqa", True),
        ("# noqa: S603", False),
        ("# nosec", True),
        ("# noqa: S603  # nosec B603", False),
        ("# noqa: S603  # nosec", True),
        ("# type: ignore", True),
        ("# type: ignore[arg-type]", False),
        ("# pragma: no cover", True),
        ("# pragma: no cover - trivial delegation", False),
        ("# its nosec bookkeeping", False),
    ],
)
def test_a_loose_suppression_is_seen(comment: str, loose: bool) -> None:
    """The scan above finds nothing, so show that it would have.

    Args:
        comment: One comment.
        loose: Whether it should be reported.
    """
    assert loose_suppressions(comment) is loose


def test_a_tool_pinned_in_two_places_has_one_version() -> None:
    """Dependabot moves none of these, so a bump by hand can miss one of the two."""
    cfg = settings()
    revisions = dict(re.findall(r"repo: \S+/([\w-]+)\n(?:\s*#.*\n)*\s*rev: '?v?([\d.]+)'?", HOOKS))
    assert set(re.findall(r"uvx ruff@([\d.]+)", CI)) == {revisions["ruff-pre-commit"]}
    assert cfg.bandit_version == f"=={revisions['bandit']}"
    weekly = (ROOT / ".github" / "workflows" / "weekly.yml").read_text(encoding="utf-8")
    [hook] = re.findall(r"entry: uvx arbitre@([\d.]+)", HOOKS)
    assert re.findall(r"uvx arbitre@([\d.]+)", weekly) == [hook]
    assert set(re.findall(r"uvx radon@([\d.]+)", CI)) == {cfg.radon_version.removeprefix("==")}
    assert set(re.findall(r" mypy@([\d.]+)", CI)) == {cfg.mypy_version.removeprefix("==")}
    release = (ROOT / ".github" / "workflows" / "rhiza_release.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"--from (cyclonedx-bom\S+)", release)) == {CYCLONEDX_PY}


def test_every_workflow_uses_one_uv() -> None:
    """The release has to build with the uv the tests ran under."""
    versions = {
        version
        for path in WORKFLOWS
        for version in re.findall(r"astral-sh/setup-uv@.*\n\s+with:\n\s+version: \"(.+?)\"", path.read_text("utf-8"))
    }
    assert len(versions) == 1


def test_the_oldest_uv_doctor_accepts_is_tested_and_documented() -> None:
    """``doctor`` accepted 0.4.0 for as long as nothing ran a task on it (#487)."""
    minimum = next(tool.minimum for tool in TOOLS if tool.name == "uv")
    runs = job(CI, "minimum-uv")
    assert re.findall(r" uv==(\S+)", runs) == [minimum]
    assert {"RHIZA_UV_BIN=", "RHIZA_UVX_BIN="} <= set(re.findall(r"RHIZA_UVX?_BIN=", runs))
    assert "pytest integration -m python --require-tools" in runs
    for page in ("README.md", "docs/getting_started.md", "docs/tasks.md"):
        named = re.findall(r"(\d+\.\d+\.\d+) or newer", (ROOT / page).read_text(encoding="utf-8"))
        assert named == [minimum], page


def workflow_tools() -> set[str]:
    """List what the workflows start with ``uvx``.

    Returns:
        Each tool as written, with its version if it has one.
    """
    tools = set()
    for path in WORKFLOWS:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#") or not (command := re.search(r"\buvx (.+)", line)):
                continue
            words = re.sub(r"--(with|python) (\"[^\"]*\"|\S+) ", "", command[1]).removeprefix("--from ").split()
            tools.add(words[0].strip("'"))
    return tools


def release_packages() -> set[str]:
    """List what the release workflow adds to a ``uv run`` with ``--with``.

    Returns:
        Each package as written, with its version if it has one.
    """
    release = (ROOT / ".github" / "workflows" / "rhiza_release.yml").read_text(encoding="utf-8")
    commands = "\n".join(line for line in release.splitlines() if not line.lstrip().startswith("#"))
    return {package.strip("'\"") for package in re.findall(r" --with[ =](\S+)", commands)}


def test_every_tool_a_workflow_runs_has_a_version() -> None:
    """``uvx tool`` takes the newest, so the same commit can pass today and fail tomorrow.

    A range does too, only less often (#480).
    """
    tools = workflow_tools() | release_packages()
    assert any(tool.startswith("packaging") for tool in tools), "the scan no longer sees the commands"
    assert {tool for tool in tools if not re.fullmatch(r"[\w.-]+(@|==)\d[\w.]*", tool)} == UNPINNED_IN_CI


def test_the_release_is_built_with_exact_versions() -> None:
    """``[build-system]`` names its tools without one, and they build what is published (#480)."""
    build = {re.split(r"[^\w-]", requirement)[0] for requirement in MANIFEST["build-system"]["requires"]}
    pins = dict(pin.split("==") for pin in MANIFEST["tool"]["uv"]["build-constraint-dependencies"])
    assert build == set(pins)


def test_every_manual_pin_is_on_the_list() -> None:
    """Dependabot reads no ``run:`` line, so its file says which versions a person raises (#448)."""
    listed = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    notes = listed[listed.index("#   * ") :]
    tools = workflow_tools() | release_packages() | set(MANIFEST["tool"]["uv"]["build-constraint-dependencies"])
    pinned = {re.split(r"[@=<>]", tool)[0] for tool in tools - UNPINNED_IN_CI}
    assert pinned >= {"ruff", "radon", "git-cliff"}, "the scan no longer sees the commands"
    assert {name for name in pinned if not re.search(rf"\b{name}\b", notes)} == set()


def test_the_gates_job_is_described_in_full() -> None:
    """CLAUDE.md names what the job runs, and left ``coverage`` out for a while (#448)."""
    guide = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    entry = re.search(r"^- \*\*`gates`\*\*.*?(?=^- \*\*`)", guide, re.MULTILINE | re.DOTALL)
    assert entry
    tasks = {command.split()[0] for command in re.findall(r"uv run rhiza-task (.+)", job(CI, "gates"))}
    assert {task for task in tasks - {"all"} if f"`{task}`" not in entry[0]} == set()


def test_ci_runs_the_documented_checks() -> None:
    """The pre-push list and the ``gates`` job are one list, so neither can lose a gate alone."""
    ran = set(re.findall(r"uv run rhiza-task (.+)", job(CI, "gates")))
    assert "all --strict" in ran
    for page in ("CONTRIBUTING.md", "README.md"):
        text = (ROOT / page).read_text(encoding="utf-8")
        block = next(b for b in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) if "rhiza-task test-pyproject" in b)
        assert set(re.findall(r"uv run rhiza-task (.+)", block)) == ran, page


def test_the_suite_also_runs_through_a_symlink() -> None:
    """Two tests failed there, on a Mac only, where no job looked (#482)."""
    assert 'PYTHONPATH="$RUNNER_TEMP/linked/src" uv run --group test pytest -q' in job(CI, "gates")


def test_this_repository_runs_every_check_a_python_project_gets() -> None:
    """A check that rhiza-task adds for Python projects must reach this one."""
    assert settings().rhiza_checks == rhiza_checks_for(("python",))


@pytest.mark.usefixtures("recorder")
def test_every_page_is_in_the_menu() -> None:
    """``book-nav`` runs only on the branch that publishes, so this asks on a pull request too."""
    cfg = settings()
    assert cfg.book_strict
    assert cfg.book_nav_strict
    config = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert pages_outside(cfg, config, re.findall(r"[\w/]+\.md$", config, re.MULTILINE)) == []


def test_ci_declares_the_release_flow() -> None:
    """Without the declaration, pytest-rhiza skips its check that bumpversion never commits or tags."""
    assert re.search(r'^      RHIZA_RELEASE_FLOW: "1"$', job(CI, "gates"), re.MULTILINE)


def test_ci_covers_every_system_and_supported_python() -> None:
    """A Python the package says it supports is one the tests run on."""
    matrix = job(CI, "test")
    systems = re.search(r"os: \[(.+)\]", matrix)
    pythons = re.search(r"python-version: \[(.+)\]", matrix)
    assert systems is not None
    assert pythons is not None
    assert set(systems[1].split(", ")) == {"ubuntu-latest", "macos-latest", "windows-latest"}
    supported = re.findall(r"Python :: (3\.\d+)", "\n".join(MANIFEST["project"]["classifiers"]))
    assert re.findall(r"3\.\d+", pythons[1]) == supported


def test_a_release_is_published_only_after_its_package() -> None:
    """The GitHub release stays a draft until PyPI has the files that the build job made."""
    release = (ROOT / ".github" / "workflows" / "rhiza_release.yml").read_text(encoding="utf-8")
    needs = {}
    for name in ("build", "draft-release", "pypi", "finalise-release"):
        found = re.search(r"^    needs: \[?(.+?)\]?$", job(release, name), re.MULTILINE)
        assert found, f"{name} waits for nothing"
        needs[name] = set(found[1].split(", "))
    assert needs["build"] >= {"tag"}
    assert needs["draft-release"] >= {"build"}
    assert needs["pypi"] >= {"build", "draft-release"}
    assert needs["finalise-release"] >= {"pypi"}
    assert "if: needs.pypi.result == 'success'" in job(release, "finalise-release")


def test_the_book_is_served_to_this_machine_only() -> None:
    """Without ``--bind`` the server listens on every interface (#436)."""
    source = (ROOT / "src" / "rhiza_task" / "tasks" / "book.py").read_text(encoding="utf-8")
    calls = re.findall(r'"http\.server".*', source)
    assert calls
    assert all('"--bind", "127.0.0.1"' in call for call in calls)


def test_the_paper_quotes_the_limits_in_force() -> None:
    """The paper's table holds settings, which a build can compare, and no measured counts."""
    text = (ROOT / "docs" / "paper" / "paper.tex").read_text(encoding="utf-8")
    table = re.search(r"limit & value.*?\\midrule(.*?)\\bottomrule", text, re.DOTALL)
    assert table
    values = [int(re.sub(r"\D", "", row.split("&")[1])) for row in table[1].split(r"\\") if "&" in row]
    cfg = settings()
    pythons = len(re.findall(r"Python :: 3\.\d+", "\n".join(MANIFEST["project"]["classifiers"])))
    expected = [cfg.coverage_fail_under, cfg.docs_coverage_fail_under, cfg.complexity_max]
    assert values == [*expected, len(MANIFEST["project"]["dependencies"]), int(f"3{pythons}")]
