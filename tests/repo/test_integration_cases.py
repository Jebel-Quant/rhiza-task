"""Every registered task has a real run, or a written reason it has none (#253).

``integration/cases.toml`` is the integration suite's case table, and this file reads it
*without running anything*: the suite itself lives in ``integration/`` and starts real
processes, which nothing under ``tests/`` may do. What this file adds is the half that
used to be prose in ``CLAUDE.md``'s *Where the gates run* -- a hand-kept list that nothing
failed against, so #244, #245 and #246 each needed someone to remember their CI step and
#247 shipped with none. Now a task registered with no case, no ``[[elsewhere]]`` entry and
no ``[[exempt]]`` entry fails here, in every ``test`` run.

The file is read with ``tomllib`` rather than by importing ``integration/test_cases.py``:
that directory is not a package and is not on this suite's path, and the table is data, so
both sides parse the same file rather than one importing the other.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from rhiza_task.spec import REGISTRY, lookup

ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = ROOT / "integration"
WORKFLOWS = ROOT / ".github" / "workflows"
STATUSES = {"ok", "failed", "skipped"}

TABLE: dict[str, Any] = tomllib.loads((INTEGRATION / "cases.toml").read_text(encoding="utf-8"))
CASES: list[dict[str, Any]] = TABLE["case"]
ELSEWHERE: list[dict[str, Any]] = TABLE.get("elsewhere", [])
EXEMPT: list[dict[str, Any]] = TABLE.get("exempt", [])


def closure(name: str, layers: list[str]) -> set[str]:
    """Return the registry keys a task name resolves to, plus all its prerequisites.

    Resolved through :func:`lookup`, the runner's own resolution, so a bare ``install``
    under ``go:all`` means ``go:install`` exactly as it does at run time.

    Args:
        name: A task name or registry key.
        layers: The layers to resolve bare names against.

    Returns:
        Every key the runner would attempt for ``name``.
    """
    seen: set[str] = set()
    pending = [name]
    while pending:
        spec = lookup(pending.pop(), layers)
        if spec is None or spec.key in seen:
            continue
        seen.add(spec.key)
        pending.extend(spec.needs)
    return seen


def layers_of(key: str) -> list[str]:
    """Return the layer list a key resolves under: its own layer, or none when neutral.

    Args:
        key: A registry key.

    Returns:
        ``["go"]`` for ``go:all``, ``[]`` for ``fmt``.
    """
    layer, sep, _ = key.partition(":")
    return [layer] if sep else []


def covered_by_cases() -> set[str]:
    """Return every key some case runs for real.

    A case expecting ``ok`` under ``--strict`` covers its task's prerequisites too: under
    ``--strict`` a prerequisite that skips is a failure, so the case passing means each one
    measured something. Any other case covers its own task only.

    Returns:
        The covered registry keys.
    """
    covered: set[str] = set()
    for case in CASES:
        if case["status"] == "ok" and "--strict" in case.get("flags", []):
            covered |= closure(case["task"], [case["fixture"].split("/")[0]])
        else:
            covered.add(case["task"])
    return covered


def invocations(workflow: str) -> str:
    """Return a workflow's text with comment lines removed.

    A comment naming a task is how the old prose list went stale, so it must not count as
    the task running.

    Args:
        workflow: A file name under ``.github/workflows``.

    Returns:
        The non-comment lines, joined.
    """
    lines = (WORKFLOWS / workflow).read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


@pytest.mark.usefixtures("registered")
def test_every_task_has_a_case_or_an_entry() -> None:
    """A registered task with no case, no ``[[elsewhere]]`` and no ``[[exempt]]`` fails."""
    accounted = covered_by_cases() | {e["task"] for e in ELSEWHERE} | {e["task"] for e in EXEMPT}
    missing = sorted(set(REGISTRY) - accounted)
    assert not missing, (
        f"no real run recorded for {missing}: add a [[case]] to integration/cases.toml, "
        "or an [[elsewhere]] / [[exempt]] entry saying why not"
    )


@pytest.mark.usefixtures("registered")
def test_no_task_is_accounted_for_twice() -> None:
    """An entry for a task a case already covers is stale -- the migration that added the case should delete it."""
    covered = covered_by_cases()
    elsewhere = [e["task"] for e in ELSEWHERE]
    exempt = [e["task"] for e in EXEMPT]
    assert not covered & set(elsewhere), f"covered by a case, still listed as elsewhere: {covered & set(elsewhere)}"
    assert not covered & set(exempt), f"covered by a case, still listed as exempt: {covered & set(exempt)}"
    assert not set(elsewhere) & set(exempt)
    assert len(elsewhere) == len(set(elsewhere))
    assert len(exempt) == len(set(exempt))


@pytest.mark.usefixtures("registered")
def test_every_row_names_a_registered_task() -> None:
    """A renamed or removed task leaves no row behind naming it."""
    named = [row["task"] for row in (*CASES, *ELSEWHERE, *EXEMPT)]
    unknown = sorted({task for task in named if task not in REGISTRY})
    assert not unknown, f"not registry keys: {unknown}"


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case_rows_are_well_formed(case: dict[str, Any]) -> None:
    """Each case points at fixtures that exist, a known status, and a task in its fixture's layer.

    Args:
        case: One ``[[case]]`` row.
    """
    assert (INTEGRATION / "fixtures" / case["fixture"]).is_dir()
    if "overlay" in case:
        assert (INTEGRATION / "fixtures" / case["overlay"]).is_dir()
    assert case["status"] in STATUSES
    layer = case["fixture"].split("/")[0]
    assert layers_of(case["task"]) in ([], [layer]), f"{case['task']} run against a {layer} fixture"


def test_case_ids_are_unique() -> None:
    """Duplicate ids would make two cases share one pytest node id."""
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids))


@pytest.mark.usefixtures("registered")
@pytest.mark.parametrize("entry", ELSEWHERE, ids=[entry["task"] for entry in ELSEWHERE])
def test_elsewhere_entries_name_a_real_invocation(entry: dict[str, Any]) -> None:
    """The named workflow invokes ``rhiza-task <runs>`` outside a comment, and ``runs`` pulls in the task.

    Args:
        entry: One ``[[elsewhere]]`` row.
    """
    runs = entry.get("runs", entry["task"].rpartition(":")[2])
    pattern = rf"rhiza-task\s+{re.escape(runs)}(?![\w:-])"
    assert re.search(pattern, invocations(entry["workflow"])), f"{entry['workflow']} never runs `rhiza-task {runs}`"
    assert entry["task"] in closure(runs, layers_of(entry["task"])), f"`{runs}` does not run {entry['task']}"


@pytest.mark.parametrize("entry", EXEMPT, ids=[entry["task"] for entry in EXEMPT])
def test_exemptions_give_a_reason(entry: dict[str, Any]) -> None:
    """An exemption is a decision, so it carries the reason; an empty one is an omission.

    Args:
        entry: One ``[[exempt]]`` row.
    """
    assert entry.get("reason", "").strip()


@pytest.mark.parametrize("layer", ["python", "go", "rust"])
def test_every_layer_keeps_the_shared_contract(layer: str) -> None:
    """A real run in each layer proves what a workflow relies on without knowing the language.

    The coverage and SBOM paths are read by the book and by a release, and ``complexity`` has
    to fail as well as pass, or a ceiling that never reaches the tool would look the same.

    Args:
        layer: The language layer.
    """
    written = {(case["task"], name) for case in CASES if case["status"] == "ok" for name in case.get("files", [])}
    assert (f"{layer}:coverage", "_tests/coverage.xml") in written
    assert (f"{layer}:sbom", "sbom.cdx.json") in written
    assert {case["status"] for case in CASES if case["task"] == f"{layer}:complexity"} == {"ok", "failed"}
