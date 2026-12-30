"""Read a count back out of the reports the gates' tools already write (#236).

Registers no task, like :mod:`~rhiza_task.tasks.fences`. It exists because three layers
share one reader: ``coverage`` writes Cobertura XML to ``_tests/coverage.xml`` in Python,
Rust and Go alike -- the path book.mk's badge reads -- so the count of files a coverage run
measured is read the same way in all three.

The counts come from what the *tool* wrote rather than from a glob this package runs,
because the failure being caught is a tool that was handed input and measured none of it.
A missing report is None -- no count -- rather than zero: this module cannot tell "measured
nothing" from "wrote somewhere else", and a zero is a verdict the runner acts on. A report
that is there and makes no sense counts zero, so that the gate does not end ``ok``.

Both readers match with a regular expression rather than an XML parser. The stdlib parsers
are what bandit's B314 family warns about for untrusted input, and the only thing needed
here is one attribute per element -- a count, never a tree.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from ..spec import Measured

COBERTURA_FILENAME = re.compile(r'<class\b[^>]*\bfilename="([^"]*)"')
"""One ``<class>`` per source file, in coverage.py, cargo-llvm-cov and gocover-cobertura alike."""

JUNIT_TESTS = re.compile(r'<testsuite\b[^>]*\btests="(\d+)"')
"""pytest's ``--junitxml`` writes one ``<testsuite>``, even under xdist; summed regardless."""


def _read(report: Path) -> str | None:
    """Return a report's text, or None when there is none to read.

    Args:
        report: The report path.

    Returns:
        The text, or None when the file is missing or cannot be opened. Bytes that are not
        UTF-8 are replaced, so a garbled report is one with nothing in it to count.
    """
    try:
        return report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def cobertura_files(report: Path) -> Measured | None:
    """Return how many distinct source files a Cobertura report covers.

    Args:
        report: The Cobertura XML, normally ``_tests/coverage.xml``.

    Returns:
        The count, or None when there is no report.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     xml = Path(tmp) / "coverage.xml"
        ...     _ = xml.write_text('<class name="a" filename="src/a.py"/><class name="b" filename="src/a.py"/>')
        ...     print(cobertura_files(xml), cobertura_files(Path(tmp) / "absent.xml"))
        1 file None
    """
    text = _read(report)
    return None if text is None else Measured(len(set(COBERTURA_FILENAME.findall(text))), "file")


def junit_tests(report: Path) -> Measured | None:
    """Return how many tests a JUnit XML report says ran.

    Args:
        report: The JUnit XML pytest wrote.

    Returns:
        The count, skipped tests included, or None when there is no report.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     xml = Path(tmp) / "junit.xml"
        ...     _ = xml.write_text('<testsuites><testsuite skipped="1" tests="12"></testsuite></testsuites>')
        ...     print(junit_tests(xml))
        12 tests
    """
    text = _read(report)
    return None if text is None else Measured(sum(int(n) for n in JUNIT_TESTS.findall(text)), "test")


def cyclonedx_documents(paths: Iterable[Path]) -> Measured:
    """Return how many of *paths* are CycloneDX JSON documents the ``sbom`` task wrote.

    The count is of **documents**, not of components, and that is deliberate: a project
    with no dependencies has an SBOM with no components, which is a true answer rather
    than a gate that measured nothing. What *is* measuring nothing is a generator that
    exited 0 and wrote no file, or wrote something that is not an SBOM -- both count zero.

    Args:
        paths: Where the generator was asked to write.

    Returns:
        The count of readable JSON documents declaring ``"bomFormat": "CycloneDX"``.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     good, bad = Path(tmp) / "a.json", Path(tmp) / "b.json"
        ...     _ = good.write_text('{"bomFormat": "CycloneDX", "components": []}')
        ...     _ = bad.write_text("not json")
        ...     print(cyclonedx_documents([good, bad, Path(tmp) / "absent.json"]))
        1 SBOM
    """
    count = 0
    for path in paths:
        text = _read(path)
        try:
            document = json.loads(text) if text is not None else None
        except ValueError:
            document = None
        if isinstance(document, dict) and document.get("bomFormat") == "CycloneDX":
            count += 1
    return Measured(count, "SBOM")
