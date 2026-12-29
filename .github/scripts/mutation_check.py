"""Change one operator at a time and fail when no test notices (#445).

The coverage floor proves that every line runs under a test. It cannot say that a test would
fail if the line were wrong: doing this by hand once found dozens of comparisons in fully
covered code that could be reversed with the suite still green (#436).

Four kinds of change are made, all in ``src/``: a comparison is reversed or moved by one, ``and``
becomes ``or``, a ``not`` is dropped, and a ``True`` becomes ``False``. Each is tried in a copy
of the repository, against the unit suite, which needs seconds because it starts no tool.

- With ``--base REF`` only the lines changed since ``REF`` are tried. That is the pull request
  check.
- Without it everything is tried, or one part of it with ``--shard 1/4``. That is the weekly run.

``mutation_accepted.toml`` lists the changes no test needs to notice, each with its reason. They
are named by function and expression, not by line, so that moving code does not touch the list.
An entry that names nothing any more fails, and so does one that a test has started to notice.

A changed program runs with the rights of whoever starts this, and the change can be to a check
that guards a deletion. In CI that is a machine that is thrown away; elsewhere, use a sandbox.

Not a ``rhiza-task`` command: #135 removed one, which depended on mutmut and which nothing ran.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "src/rhiza_task"
ACCEPTED = Path(__file__).with_name("mutation_accepted.toml")
OWN_TESTS = "tests/test_mutation_check.py"
TIMEOUT = 180
"""Seconds for one run of the suite. A change that makes it hang has been noticed."""

SWAPS: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}


@dataclass(frozen=True)
class Mutant:
    """One change to one file.

    Attributes:
        path: The file, relative to the repository.
        line: The line the change is on.
        name: What identifies it in the accepted list.
        text: The whole file with the change made.
    """

    path: str
    line: int
    name: str
    text: str


def replacement(node: ast.AST) -> str | None:
    """Write the changed form of an expression.

    Args:
        node: Any node of the tree.

    Returns:
        The new source, or None for a node that is not changed.
    """
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return ast.unparse(ast.Compare(node.left, [SWAPS[type(node.ops[0])]()], node.comparators))
    if isinstance(node, ast.BoolOp):
        return ast.unparse(ast.BoolOp(ast.Or() if isinstance(node.op, ast.And) else ast.And(), node.values))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return ast.unparse(node.operand)
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return str(not node.value)
    return None


def labels(tree: ast.AST) -> dict[ast.AST, str]:
    """Name the booleans by what they are given to, since many share a function.

    Args:
        tree: The parsed file.

    Returns:
        A prefix, such as ``target.mkdir exist_ok=``, for each value of a call's keyword, a
        parameter's default or an annotated field.
    """
    found: dict[ast.AST, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            found |= {kw.value: f"{ast.unparse(node.func)} {kw.arg}=" for kw in node.keywords}
        elif isinstance(node, ast.arguments):
            plain = [*node.posonlyargs, *node.args]
            pairs = [*zip(reversed(plain), reversed(node.defaults), strict=False)]
            pairs += [(arg, default) for arg, default in zip(node.kwonlyargs, node.kw_defaults, strict=True) if default]
            found |= {default: f"{arg.arg}=" for arg, default in pairs}
        elif isinstance(node, ast.AnnAssign) and node.value:
            found[node.value] = f"{ast.unparse(node.target)}="
    return found


def scoped(node: ast.AST, scope: str = "") -> Iterator[tuple[ast.AST, str]]:
    """Walk a tree in source order, naming the function or class around each node.

    Args:
        node: Where to start.
        scope: The dotted name so far.

    Yields:
        Each node below ``node`` with its scope.
    """
    for child in ast.iter_child_nodes(node):
        inner = scope
        if isinstance(child, ast.FunctionDef | ast.ClassDef):
            inner = f"{scope}.{child.name}".lstrip(".")
        yield child, inner
        yield from scoped(child, inner)


def spliced(lines: list[str], node: ast.expr, new: str) -> tuple[str, str] | None:
    """Put a new expression where a node is.

    Args:
        lines: The file, by line.
        node: The expression to replace.
        new: Its replacement.

    Returns:
        The old expression and the new file, or None when the node's position cannot be used:
        it spans lines, or it is inside an f-string, where Python 3.11 reports a wrong one.
    """
    if node.lineno != node.end_lineno:
        return None
    raw = lines[node.lineno - 1].encode()
    old = raw[node.col_offset : node.end_col_offset].decode(errors="replace").strip()
    try:
        same = ast.dump(ast.parse(old, mode="eval").body) == ast.dump(node)
    except SyntaxError:
        same = False
    if not same:
        return None
    line = raw[: node.col_offset] + f"({new})".encode() + raw[node.end_col_offset :]
    return old, "".join([*lines[: node.lineno - 1], line.decode(), *lines[node.lineno :]])


def mutants(path: str, source: str) -> list[Mutant]:
    """List every change to one file.

    Args:
        path: The file's name, for the result.
        source: Its text.

    Returns:
        The changes, in source order. A second one of the same name in the same function is
        numbered.
    """
    lines = source.splitlines(keepends=True)
    seen: Counter[str] = Counter()
    found = []
    tree = ast.parse(source)
    given = labels(tree)
    for node, scope in scoped(tree):
        new = replacement(node)
        if new is None or not isinstance(node, ast.expr) or "pragma: no cover" in lines[node.lineno - 1]:
            continue
        change = spliced(lines, node, new)
        if change is None:
            continue
        label = given.get(node, "") if isinstance(node, ast.Constant) else ""
        name = f"{path}::{scope}: {label}{change[0]} -> {new}"
        seen[name] += 1
        if seen[name] > 1:
            name += f" #{seen[name]}"
        found.append(Mutant(path, node.lineno, name, change[1]))
    return found


def all_mutants(root: Path) -> list[Mutant]:
    """List every change to the package.

    Args:
        root: The repository.

    Returns:
        The changes, file by file.
    """
    files = sorted((root / SOURCE).rglob("*.py"))
    return [m for f in files for m in mutants(f.relative_to(root).as_posix(), f.read_text(encoding="utf-8"))]


def changed_lines(diff: str) -> set[tuple[str, int]]:
    """Read which lines a diff adds or alters.

    Args:
        diff: The output of ``git diff --unified=0``.

    Returns:
        Pairs of file and line, numbered as in the new version.
    """
    changed: set[tuple[str, int]] = set()
    path = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
        elif hunk := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line):
            start = int(hunk[1])
            changed |= {(path, number) for number in range(start, start + int(hunk[2] or 1))}
    return changed


def since(base: str, root: Path) -> set[tuple[str, int]]:
    """Ask git what changed in the package since a commit.

    Args:
        base: The commit to compare with, such as ``origin/main``.
        root: The repository.

    Returns:
        Pairs of file and line.
    """
    vector = ["git", "diff", "--unified=0", "--no-color", "--no-ext-diff", f"{base}...HEAD", "--", SOURCE]
    done = subprocess.run(  # noqa: S603  # nosec B603
        vector, cwd=root, stdout=subprocess.PIPE, encoding="utf-8", check=True
    )
    return changed_lines(done.stdout)


def suite_passes(copy: Path) -> bool:
    """Run the unit suite in a copy.

    Args:
        copy: The copy.

    Returns:
        Whether every test passed.
    """
    # Not this script's own tests: one looks for every accepted change in the source, so it would
    # fail for each of them once it is made, and all would count as noticed.
    vector = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests", f"--ignore={OWN_TESTS}"]
    # A home of its own, so that a changed program looks for the user's files there.
    home = {"HOME": str(copy.parent), "USERPROFILE": str(copy.parent), "TMPDIR": str(copy.parent)}
    env = {**os.environ, **home, "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            vector,
            cwd=copy,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return done.returncode == 0


def unnoticed(todo: list[Mutant], root: Path) -> list[Mutant]:
    """Try changes one after another in one copy of the repository.

    Args:
        todo: The changes.
        root: The repository.

    Returns:
        Those the suite passed with.

    Raises:
        SystemExit: When the suite fails with no change made, which would hide everything.
    """
    skipped = shutil.ignore_patterns(".git", ".venv", "__pycache__", "_tests", "_book", "dist", "node_modules")
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "copy"
        shutil.copytree(root, copy, ignore=skipped)
        if not suite_passes(copy):
            sys.exit("the unit suite fails before anything is changed")
        found = []
        for mutant in todo:
            target = copy / mutant.path
            original = target.read_bytes()
            target.write_text(mutant.text, encoding="utf-8")
            if suite_passes(copy):
                found.append(mutant)
            target.write_bytes(original)
    return found


def in_parallel(todo: list[Mutant], root: Path, workers: int) -> list[Mutant]:
    """Share the changes between copies.

    Args:
        todo: The changes.
        root: The repository.
        workers: How many copies to use at once.

    Returns:
        Those no test noticed, in source order.
    """
    parts = [part for start in range(workers) if (part := todo[start::workers])]
    if not parts:
        return []
    with ThreadPoolExecutor(len(parts)) as pool:
        found = list(chain.from_iterable(pool.map(lambda part: unnoticed(part, root), parts)))
    return sorted(found, key=lambda mutant: (mutant.path, mutant.line))


def verdict(tried: list[Mutant], survived: list[Mutant], accepted: set[str], known: set[str]) -> list[str]:
    """Say what is wrong, if anything.

    Args:
        tried: The changes that were made.
        survived: Those no test noticed.
        accepted: The names in the accepted list.
        known: The names of every possible change.

    Returns:
        One line per problem.
    """
    left = {mutant.name for mutant in survived}
    problems = [f"no test notices line {m.line}: {m.name}" for m in survived if m.name not in accepted]
    problems += [f"accepted, but there is no such code: {name}" for name in sorted(accepted - known)]
    noticed = {mutant.name for mutant in tried} & accepted - left
    return problems + [f"accepted, but a test notices it now: {name}" for name in sorted(noticed)]


def selected(every: list[Mutant], base: str | None, shard: str) -> list[Mutant]:
    """Pick the changes to try.

    Args:
        every: Every possible change.
        base: Keep only lines changed since this commit; None keeps all.
        shard: Which part of those, such as ``2/4``.

    Returns:
        The chosen ones, in source order.
    """
    if base:
        lines = since(base, ROOT)
        every = [mutant for mutant in every if (mutant.path, mutant.line) in lines]
    part, parts = map(int, shard.split("/"))
    return every[part - 1 :: parts]


def main(argv: list[str]) -> int:
    """Try the changes asked for and report.

    Args:
        argv: The command line, without the program's name.

    Returns:
        1 when there is a problem to fix, else 0.
    """
    parser = argparse.ArgumentParser(description="fail when no test notices a changed operator in src/")
    parser.add_argument("--base", help="try only the lines changed since this commit")
    parser.add_argument("--shard", default="1/1", help="try one part of them, such as 2/4")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1, help="how many to try at once")
    asked = parser.parse_args(argv)
    every = all_mutants(ROOT)
    todo = selected(every, asked.base, asked.shard)
    accepted = {entry["change"] for entry in tomllib.loads(ACCEPTED.read_text(encoding="utf-8"))["accepted"]}
    survived = in_parallel(todo, ROOT, asked.workers)
    problems = verdict(todo, survived, accepted, {mutant.name for mutant in every})
    print(f"[INFO] {len(todo)} of {len(every)} changes tried, {len(survived)} noticed by no test")
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover - the CI entry point, exercised by the job itself
    sys.exit(main(sys.argv[1:]))
