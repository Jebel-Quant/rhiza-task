"""The readers behind :meth:`rhiza_task.config.Config.load`: settings files and the environment.

``config.py`` says what the settings are and whether their values are valid. This module says
where they are written, and turns each source into plain values. It was part of ``config.py``
until that reached the accumulation ceiling (#476).

It sits below ``config`` and does not know :class:`~rhiza_task.config.Config`, so :func:`read`,
its one entry point, is given the field types and the rule for spelling a variable's name.
"""

from __future__ import annotations

import contextlib
import json
import sys
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

RETIRED = frozenset({"pytest_rhiza"})
"""Settings that no longer exist, and that a project loses nothing by: its pin of pytest-rhiza.

Most projects had it, and an error would have stopped every task in them. One whose loss
matters, such as ``rhiza_checks``, which named more checks to run, is an error like a typo.
"""


def read(
    root: Path, environ: Mapping[str, str], kinds: Mapping[str, str], field_for: Callable[[str], str]
) -> dict[str, Any]:
    """Read layers 2 to 5 of the resolution order ``config.py`` sets out, later ones winning.

    Args:
        root: Repository root.
        environ: The environment mapping.
        kinds: Each setting's annotation, by field name.
        field_for: Turns a variable's name into a field name.

    Returns:
        The settings that some layer sets, by field name.
    """
    raw: dict[str, Any] = {}
    raw.update(_from_env_file(root / ".rhiza" / ".env", kinds, field_for))
    raw.update(_from_rhiza_toml(root / "rhiza.toml", kinds))
    # Cargo before pyproject, so a repo carrying both -- a Rust crate with a Python
    # binding package, say -- resolves to the same settings as the Python-only repo it
    # grew out of, rather than to whichever manifest happened to be read last.
    raw.update(_from_manifest(root / "Cargo.toml", kinds))
    raw.update(_from_manifest(root / "pyproject.toml", kinds))
    raw.update(_from_environ(environ, kinds, field_for))
    return raw


def _from_env_file(path: Path, kinds: Mapping[str, str], field_for: Callable[[str], str]) -> dict[str, Any]:
    """Read ``.rhiza/.env``.

    An empty assignment (``RHIZA_CI_OS_MATRIX=``) is dropped rather than carried as an
    empty string, for the reason given in :func:`_from_environ`: that rule mirrors make's
    ``?=``, which is what ``rhiza_ci.yml`` relies on when it exports the matrix empty for
    every consumer so their own ``.rhiza/.env`` can answer.

    **A consequence, now that one default is non-empty.** The rule used to be justified as
    "no field's type has a meaningful empty value", and that stopped being true when
    :attr:`~rhiza_task.config.Config.mkdocs_extra_packages` gained a default: for it, empty means "install no
    plugins", which is a real choice rather than an absent one. It is expressible as
    ``mkdocs-extra-packages = []`` in a manifest, where TOML distinguishes an empty array
    from an absent key -- and *not* here or in the environment, where both arrive as the
    same empty string. The behaviour is unchanged and deliberate: the matrix case above
    needs it, and a dotenv layer cannot tell the two apart. Only the reasoning is amended,
    so a reader does not conclude from the old wording that ``[]`` is meaningless anywhere.

    Args:
        path: Path to the dotenv file.
        kinds: Each setting's annotation, by field name.
        field_for: Turns a variable's name into a field name.

    Returns:
        Parsed settings; empty when the file is absent.

    Raises:
        ValueError: When the file is not UTF-8.
    """
    if not path.is_file():
        return {}
    try:
        values = dotenv_values(path)
    except UnicodeDecodeError as exc:
        raise _not_utf8(path) from exc
    # `KEY` with no `=` parses as None; an empty string is dropped like any other.
    return _from_environ({k: v or "" for k, v in values.items()}, kinds, field_for)


def _not_utf8(path: Path) -> ValueError:
    """Say which file cannot be read, since Python's own message names only a byte (#485).

    Args:
        path: The settings file.

    Returns:
        The error to raise.
    """
    return ValueError(f"{path.name} is not valid UTF-8; save it in that encoding")


def _from_manifest(path: Path, kinds: Mapping[str, str]) -> dict[str, Any]:
    """Read ``[tool.rhiza-task]`` from a language manifest.

    ``pyproject.toml`` and ``Cargo.toml`` alike: the table is namespaced under ``tool``,
    which cargo ignores as readily as any Python build backend does, so one reader serves
    both and a Rust crate needs no file a Python project does not have.

    Args:
        path: Path to pyproject.toml or Cargo.toml.
        kinds: Each setting's annotation, by field name.

    Returns:
        Parsed settings; empty when the file or the table is absent.
    """
    return _settings(path, kinds, _own_table(path, _parse(path)))


def _from_rhiza_toml(path: Path, kinds: Mapping[str, str]) -> dict[str, Any]:
    """Read ``rhiza.toml``, the manifest-free settings file.

    Settings sit at the top level, because a file named after this tool has nothing to
    namespace against. A ``[tool.rhiza-task]`` table is honoured too, and wins when both
    are present: the pyproject spelling is what a reader will have seen first, and
    silently ignoring it would be the worst of the three possible behaviours.

    The ``tool`` table itself is left out of the top-level reading: it is a namespace, so
    another tool's table in this file is not a misspelled setting of ours.

    Args:
        path: Path to rhiza.toml.
        kinds: Each setting's annotation, by field name.

    Returns:
        Parsed settings; empty when the file is absent.
    """
    data = _parse(path)
    return _settings(path, kinds, _own_table(path, data) or {k: v for k, v in data.items() if k != "tool"})


def _parse(path: Path) -> dict[str, Any]:
    """Read a TOML file.

    Args:
        path: Path to the TOML file.

    Returns:
        The document; empty when the file is absent.

    Raises:
        ValueError: When the file is not UTF-8 or not valid TOML. A settings file that does
            not parse is a mistake worth reporting, not a file to skip -- unlike an absent one.
    """
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise _not_utf8(path) from exc
    except tomllib.TOMLDecodeError as exc:
        msg = f"{path.name} is not valid TOML: {exc}"
        raise ValueError(msg) from exc


def _own_table(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Return a document's ``[tool.rhiza-task]`` table.

    Anything else under that name is an error: ``rhiza-task = "strict"`` used to be ignored,
    so the defaults applied and nothing said so, and ``tool = 1`` was a traceback (#485).

    Args:
        path: The file the document came from.
        data: The document.

    Returns:
        The table; empty when there is none.

    Raises:
        ValueError: When ``tool`` or ``tool.rhiza-task`` is not a table.
    """
    table = data
    for key, name in (("tool", "tool"), ("rhiza-task", "tool.rhiza-task")):
        table = table.get(key, {})
        if not isinstance(table, dict):
            msg = f"{name} in {path.name} must be a table"
            # Not the TypeError ruff asks for: the CLI turns a ValueError into one line.
            raise ValueError(msg)  # noqa: TRY004
    return table


def _settings(path: Path, kinds: Mapping[str, str], table: dict[str, Any]) -> dict[str, Any]:
    """Normalise a settings table's keys and values.

    Values here are already typed by TOML, so they bypass :func:`_coerce` -- a TOML array
    arrives as a list and is tupled, nothing is parsed out of a string.

    A key that is not a setting is an error, because both tables belong to this tool and
    the only thing it can be is a mistake. It used to be dropped, so ``coverage_fail_undr =
    100`` left the floor at the shipped 90 on a green run (#287). The dotenv file and the
    environment stay lenient: both carry names that were never addressed to this package.
    ``root`` counts as unknown, since a file cannot say which repository it is in. One in
    :data:`RETIRED` is only a warning.

    Args:
        path: The file the table came from.
        kinds: Each setting's annotation, by field name.
        table: The settings as written.

    Returns:
        Parsed settings.

    Raises:
        ValueError: When the table names a setting that does not exist.
    """
    for name in [k for k in table if k.replace("-", "_") in RETIRED]:
        print(f"[WARN] {name} in {path.name} has no effect any more: take it out", file=sys.stderr)
        table = {k: v for k, v in table.items() if k != name}
    unknown = [k for k in table if k.replace("-", "_") not in kinds.keys() - {"root"}]
    if unknown:
        msg = f"unknown setting(s) in {path.name}: {', '.join(unknown)}"
        raise ValueError(msg)
    return {k.replace("-", "_"): tuple(v) if isinstance(v, list) else v for k, v in table.items()}


def _from_environ(
    environ: Mapping[str, str], kinds: Mapping[str, str], field_for: Callable[[str], str]
) -> dict[str, Any]:
    """Read settings from the process environment.

    Both ``RHIZA_CI_OS_MATRIX`` and bare ``SOURCE_FOLDER`` are accepted, because the
    reusable workflows currently pass bare make-style names on the command line and those
    jobs must keep working through the transition.

    **An empty value counts as unset.** This is not a nicety, it is the make semantics
    this layer replaces. rhiza_ci.yml's ``generate-matrix`` job exports

        RHIZA_CI_OS_MATRIX: ${{ github.repository == 'jebel-quant/rhiza'
                               && '["ubuntu-latest","macos-latest"]' || '' }}

    -- one variable, set for the mother repo and *deliberately empty* for every consumer,
    whose own ``.rhiza/.env`` is then meant to answer. make's ``?=`` treats an exported
    empty string as set, which is why the retired ``ci-os-matrix`` recipe resolved through
    ``$(or ...)``; dropping empties here is the same rule, applied one layer earlier so
    every setting gets it rather than only the one whose recipe remembered to ask.

    Args:
        environ: The environment mapping.
        kinds: Each setting's annotation, by field name.
        field_for: Turns a variable's name into a field name.

    Returns:
        Parsed settings.

    """
    named = ((field_for(k), v) for k, v in environ.items())
    return {k: _coerce(k, kinds[k], v) for k, v in named if k in kinds and v.strip()}


def _parse_number(value: str, decimal: bool) -> Any:
    """Read a number from a string setting, or return the string when it is not one.

    Args:
        value: The stripped string.
        decimal: Whether a decimal such as ``85.5`` is a number here. It is one for a numeric
            setting in TOML, and was refused in the environment until #419. ``nan`` and
            ``inf`` come back as floats, which :meth:`~rhiza_task.config.Config._validate_types` rejects.

    Returns:
        An ``int`` where the text is one, else a ``float`` when ``decimal``, else ``value``.
    """
    for parse in (int, float) if decimal else (int,):
        with contextlib.suppress(ValueError):
            return parse(value)
    return value


def _coerce(name: str, kind: str, value: str) -> Any:
    """Turn a string setting into its field's type, as far as the string allows.

    Three shapes exist in ``.rhiza/.env`` today and all must keep parsing: a JSON array
    (``RHIZA_CI_OS_MATRIX=["ubuntu-latest","macos-latest"]``), a semicolon-separated list
    (``LICENSE_FAIL_ON=GPL;LGPL;AGPL``), and a plain scalar.

    Which shape applies is decided by the field, not guessed from the text. It used to be
    guessed, so ``DOCKER_IMAGE=2024`` arrived as an int (#296). A string that does not fit
    its field is returned as it is, for :meth:`~rhiza_task.config.Config._validate_types` to report.

    Args:
        name: The field the value is for.
        kind: That field's annotation.
        value: The raw string.

    Returns:
        A ``str``, ``int``, ``float``, ``bool`` or ``tuple[str, ...]``.

    Raises:
        ValueError: When a list setting opens with ``[`` and is not a JSON array.
    """
    value = value.strip()
    if kind == "tuple[str, ...]":
        if value.startswith("["):
            try:
                return tuple(json.loads(value))
            except ValueError as exc:
                msg = f"{name} is not a valid JSON list (got {value!r})"
                raise ValueError(msg) from exc
        return tuple(p for p in value.split(";") if p) if ";" in value else value
    if kind == "bool" and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if kind in {"bool", "int"}:
        # `1` and `0` stay ints on a bool field, which is how `RHIZA_STRICT=1` is spelled.
        return _parse_number(value, decimal=kind == "int")
    return value
