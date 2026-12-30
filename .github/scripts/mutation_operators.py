"""The changes ``mutation_check.py`` tries, and the names it knows them by.

There are four kinds: a comparison is reversed or moved by one, ``and`` becomes ``or``, a ``not``
is dropped, and a ``True`` becomes ``False``. A name holds the function and the expression, not
the line, so that moving code does not touch ``mutation_accepted.toml``.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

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
