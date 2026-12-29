"""Read back what a built sdist or wheel says about itself, for ``dist-check``.

Registers no task, like :mod:`~rhiza_task.tasks.reports`. :mod:`~rhiza_task.tasks.dist`
builds the distributions and judges them; this module only opens them. Extracted when
``dist.py`` reached the accumulation ceiling (#458).
"""

from __future__ import annotations

import tarfile
import zipfile
from dataclasses import dataclass, field
from email.message import Message
from email.parser import HeaderParser
from pathlib import Path

from ..spec import Failed


@dataclass(frozen=True)
class Artifact:
    """What one distribution says about itself, read from the archive.

    Attributes:
        name: The archive's filename, for messages.
        version: ``Version`` from its metadata.
        license_files: Its ``License-File`` entries, in order.
        contents: The bytes of each licence file found in the archive, keyed by the path the
            metadata (or the project's declaration) uses. A path with no entry is missing.
    """

    name: str
    version: str
    license_files: tuple[str, ...]
    contents: dict[str, bytes] = field(default_factory=dict)


def read_sdist(path: Path, declared: list[str]) -> Artifact:
    """Read an sdist's ``PKG-INFO`` and the licence files it holds.

    Args:
        path: The ``.tar.gz``.
        declared: The project's declared licence files, looked up as well as the metadata's.

    Returns:
        The artifact as the archive describes it.

    Raises:
        Failed: When the archive has no top-level ``PKG-INFO``.
    """
    with tarfile.open(path) as archive:
        members = {m.name: m for m in archive.getmembers() if m.isfile()}
        top = next(iter(members), "").split("/")[0]
        info = members.get(f"{top}/PKG-INFO")
        if info is None:
            raise Failed(1, f"{path.name} has no {top}/PKG-INFO")
        metadata = _parse(_read_member(archive, info))
        license_files = tuple(metadata.get_all("License-File") or ())
        contents = {
            p: _read_member(archive, members[f"{top}/{p}"])
            for p in {*license_files, *declared}
            if f"{top}/{p}" in members
        }
    return Artifact(path.name, metadata.get("Version", ""), license_files, contents)


def read_wheel(path: Path, declared: list[str], rebuilt: bool = False) -> Artifact:
    """Read a wheel's ``METADATA`` and the licence files it holds.

    PEP 639 puts a licence file under ``<dist-info>/licenses/<path>``; setuptools before it
    wrote ``<dist-info>/<path>``. Either counts as present.

    Args:
        path: The ``.whl``.
        declared: The project's declared licence files, looked up as well as the metadata's.
        rebuilt: Whether this wheel was rebuilt from the sdist, which the name then says.

    Returns:
        The artifact as the archive describes it.

    Raises:
        Failed: When the wheel does not hold exactly one ``.dist-info/METADATA``.
    """
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        found = [n for n in names if n.endswith(".dist-info/METADATA") and n.count("/") == 1]
        if len(found) != 1:
            raise Failed(1, f"{path.name} holds {len(found)} .dist-info/METADATA files, not one")
        info = found[0].rsplit("/", 1)[0]
        metadata = _parse(archive.read(found[0]))
        license_files = tuple(metadata.get_all("License-File") or ())
        members = {p: _wheel_member(names, info, p) for p in {*license_files, *declared}}
        contents = {p: archive.read(m) for p, m in members.items() if m is not None}
    name = f"{path.name} (rebuilt from the sdist)" if rebuilt else path.name
    return Artifact(name, metadata.get("Version", ""), license_files, contents)


def _wheel_member(names: set[str], info: str, path: str) -> str | None:
    """Locate a licence file in a wheel, in either layout.

    Args:
        names: Every member name in the wheel.
        info: Its ``.dist-info`` folder.
        path: The licence file's project-relative path.

    Returns:
        The member name, or ``None`` when the wheel does not hold it.
    """
    return next((m for m in (f"{info}/licenses/{path}", f"{info}/{path}") if m in names), None)


def _read_member(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    """Return a regular file's bytes from a tar archive.

    Args:
        archive: The open archive.
        member: A regular-file member of it.

    Returns:
        The file's contents.
    """
    handle = archive.extractfile(member)
    return handle.read() if handle is not None else b""


def _parse(raw: bytes) -> Message:
    """Parse core metadata, which is RFC 822 headers followed by an optional body.

    Args:
        raw: The bytes of ``PKG-INFO`` or ``METADATA``.

    Returns:
        The parsed headers, read with ``get``/``get_all``.
    """
    return HeaderParser().parsestr(raw.decode("utf-8", errors="replace"))
