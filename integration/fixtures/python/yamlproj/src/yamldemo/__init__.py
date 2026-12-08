"""Parse YAML through a module whose import name differs from its distribution."""

import yaml


def load(text: str) -> object:
    """Parse YAML."""
    return yaml.safe_load(text)
