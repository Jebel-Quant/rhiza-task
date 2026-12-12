"""Imports a package only the ``test`` dependency group provides, at module level.

The bug test-minimal exists for (rhiza#1904): every gate that syncs the groups passes, and
``import demo.report`` fails for a user of the plain package.
"""

import pytest_cov

PLUGIN = pytest_cov.__name__
