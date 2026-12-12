"""Options and collection rules for the integration suite (#253).

This directory is deliberately **not** under ``tests/``. The unit suite's autouse
``no_real_subprocess`` guard lives in ``tests/conftest.py`` and refuses every process start,
and pytest applies a conftest to every directory below it, so a suite under ``tests/`` would
either be refused by that guard or need it bent. Here, as a sibling, the guard stays exactly
as it is and this suite starts real processes on purpose. ``pytest.ini``'s
``testpaths = tests`` keeps ``rhiza-task test`` and a bare ``pytest`` from collecting it.

Run it as ``uv run pytest integration``, or one layer with ``-m python``, ``-m go`` or
``-m rust``.
"""

from __future__ import annotations

import pytest

# The fixture trees are projects the cases run tasks *against*. The python ones carry their
# own `tests/` folder, which pytest would otherwise collect as part of this suite.
collect_ignore_glob = ["fixtures/*"]

LAYERS = ("python", "go", "rust")


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register ``--require-tools``.

    Args:
        parser: pytest's option parser.
    """
    parser.addoption(
        "--require-tools",
        action="store_true",
        default=False,
        help="fail, rather than skip, a case whose toolchain is not on PATH (CI sets this)",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register one marker per language layer, so ``-m go`` selects that layer's cases.

    Args:
        config: pytest's config object.
    """
    for layer in LAYERS:
        config.addinivalue_line("markers", f"{layer}: cases run against a {layer} fixture")
