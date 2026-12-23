"""README's task table names every registered task.

The table is written by hand and the registry is not, so a task could ship without
appearing on the page a newcomer reads first. Five had, among them ``audit`` and ``links``,
and no gate compared the two (#290).

Checked row by row rather than over the whole file, because one name can belong to several
sections: ``complexity`` was in the Quality row and missing from Rust's and Go's, which a
search of the page for the word would have passed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from rhiza_task.spec import REGISTRY

README = Path(__file__).resolve().parents[1] / "README.md"


def documented_tasks() -> dict[str, set[str]]:
    """Read the ``section | tasks`` table out of the README.

    Returns:
        The backticked task names in each row, by the section the row is for.
    """
    text = README.read_text(encoding="utf-8")
    table = text.split("| section | tasks |", 1)[1].split("\n\n", 1)[0]
    rows = re.findall(r"^\| ([^|`]+) \| (.+) \|$", table, flags=re.MULTILINE)
    return {section: set(re.findall(r"`([^`]+)`", tasks)) for section, tasks in rows}


@pytest.mark.usefixtures("registered")
def test_every_task_is_in_its_sections_readme_row() -> None:
    """A registered, non-hidden task missing from its section's row fails, and is named."""
    documented = documented_tasks()
    missing = sorted(
        f"{spec.section}: {spec.name}"
        for spec in REGISTRY.values()
        if not spec.hidden and spec.name not in documented.get(spec.section, set())
    )
    assert not missing, f"README.md's task table is missing {missing}"
