"""The fixture's one test."""

from demo import add


def test_add():
    """Add two numbers."""
    assert add(1, 2) == 3
