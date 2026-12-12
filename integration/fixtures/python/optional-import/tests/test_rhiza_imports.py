"""A stand-in for the import test rhiza's python-core ships: import every module of ``demo``."""

import importlib
import pkgutil

import demo


def test_every_module_imports():
    """Each module loads with only the core dependencies installed."""
    for module in pkgutil.walk_packages(demo.__path__, "demo."):
        importlib.import_module(module.name)
