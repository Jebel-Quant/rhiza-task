"""The publisher guards: what a GitHub release checks around its publish step.

Three tasks, invoked by rhiza's ``rhiza_release.yml`` and by nothing else:

- ``validate-publisher`` decides whether and where a release publishes, before it does.
- ``require-distributions`` refuses to publish an empty artifact.
- ``validate-artifact-url`` checks the link a repository's own publisher reports back.

They arrived from ``release_publish.py``, a script rhiza's ``github`` bundle synced into every
consumer although the workflow only ever ran a copy checked out at a pinned commit. Here the
pin is the ``rhiza-task`` version the workflow already carries for ``dist-check`` and ``sbom``.

Two things differ from every other task, both because the caller is a workflow step:

- **The inputs are environment variables, not settings.** ``BUILDABLE`` or ``TAG`` is the
  output of an earlier job, never a repository's configuration, so none belongs in
  :class:`~rhiza_task.config.Config`.
- **Nothing here skips.** A missing input is a broken workflow, and a guard that skipped would
  let the publish go ahead unchecked, so every such case is a :class:`Failed`.

Diagnostics never echo a rejected value: an endpoint may carry credentials and the log is public.
"""

from __future__ import annotations

import ipaddress
import os
import re
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import SplitResult, unquote, urlsplit

from ..config import Config
from ..spec import Failed, Measured, task

MALFORMED = "Missing or invalid publisher configuration or output file"
"""The one message for anything unexpected, so a parser's own error cannot quote a value."""


class PublisherError(ValueError):
    """Reject publisher configuration with a credential-free diagnostic."""


def _valid_hostname(host: str) -> bool:
    """Check DNS label syntax without resolving or contacting the host.

    Args:
        host: The hostname.

    Returns:
        True when every label is well formed.
    """
    return len(host) <= 253 and all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in host.split(".")
    )


def _unsafe_characters(value: str) -> bool:
    """Detect characters unsafe for the single-line URL output contract.

    Args:
        value: The URL text.

    Returns:
        True when it holds whitespace, a control character or a shell-significant one.
    """
    return any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in '<>\\`"' for c in value)


def _port_in_range(url: SplitResult) -> bool:
    """Accept a missing port or one in 1..65535; ``url.port`` raises ValueError when malformed.

    Args:
        url: The split URL.

    Returns:
        True when the port is absent or usable.
    """
    return url.port is None or 1 <= url.port <= 65535


def _https_without_credentials(url: SplitResult) -> bool:
    """Require HTTPS with no userinfo and a well-formed optional port.

    Args:
        url: The split URL.

    Returns:
        True when all of that holds.
    """
    return (
        url.scheme == "https"
        and not url.username
        and not url.password
        and "@" not in url.netloc
        and _port_in_range(url)
        and not url.netloc.endswith(":")
    )


def _endpoint_host(host: str) -> bool:
    """Accept any IP address or a syntactically valid hostname, private ones included.

    Args:
        host: The host part of the endpoint.

    Returns:
        True when it is acceptable.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return len(host) <= 253 and _valid_hostname(host.removesuffix("."))
    return True


def valid_endpoint(value: str) -> bool:
    """Accept credential-free HTTPS upload endpoints, including private hosts.

    Examples:
        >>> valid_endpoint("https://pypi.internal/simple")
        True
        >>> valid_endpoint("http://pypi.internal/simple")
        False

    Args:
        value: The endpoint.

    Returns:
        True when it is acceptable.
    """
    try:
        url = urlsplit(value)
        return bool(
            url.netloc
            and _https_without_credentials(url)
            and _endpoint_host(url.hostname or "")
            and not _unsafe_characters(value)
        )
    except ValueError:
        return False


def _public_hostname(host: str) -> bool:
    """Accept a fully qualified hostname that is not a local or internal name.

    Args:
        host: The hostname.

    Returns:
        True when it is public.
    """
    return bool(
        "." in host
        and not host.endswith(".")
        and re.search(r"[A-Za-z]", host.rsplit(".", 1)[-1])
        and not host.endswith((".localhost", ".local", ".internal"))
        and _valid_hostname(host)
    )


def _public_host(host: str) -> bool:
    """Accept a globally routable IP address or a public hostname.

    Args:
        host: The host part of the URL.

    Returns:
        True when it is public.
    """
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return _public_hostname(host)


def _public_artifact_url(value: str) -> bool:
    """Check that ``value`` is one public, credential-free HTTPS URL.

    Args:
        value: The URL.

    Returns:
        True when it is.
    """
    try:
        url = urlsplit(value)
        return (
            value.startswith("https://")
            and _https_without_credentials(url)
            and _public_host(url.hostname or "")
            and not _unsafe_characters(unquote(value))
        )
    except ValueError:
        return False


def validate_artifact_url(value: str) -> dict[str, str]:
    """Return the optional public artifact URL output, or reject it without echoing it.

    Examples:
        >>> validate_artifact_url("")
        {}
        >>> validate_artifact_url("https://pypi.org/project/demo/")
        {'artifact_url': 'https://pypi.org/project/demo/'}

    Args:
        value: The URL a custom publisher reported, or an empty string.

    Returns:
        ``artifact_url``, or nothing when none was reported.

    Raises:
        PublisherError: When the URL is not public credential-free HTTPS.
    """
    if not value:
        return {}
    if not _public_artifact_url(value):
        message = "Publisher artifact-url must be one public credential-free HTTPS URL"
        raise PublisherError(message)
    return {"artifact_url": value}


def _validate_crates(layer: str | None, artifacts: str | None) -> bool:
    """Decide whether crates.io publishing may run (rhiza#1847).

    Opt-in only: ``pypi`` stays the default, and on a Rust project it publishes nothing,
    because no Python distribution is ever built there. Asking for ``crates`` on any other
    layer, or without knowing whether crates were built, is a configuration error rather
    than a silent no-op.

    Args:
        layer: The build job's layer.
        artifacts: The build job's ``artifacts`` output.

    Returns:
        True when the build produced crates.

    Raises:
        PublisherError: On another layer, or without a valid ``artifacts``.
    """
    if layer != "rust":
        message = "RELEASE_PUBLISHER=crates requires the Rust layer"
        raise PublisherError(message)
    if artifacts not in {"true", "false"}:
        message = "Missing or invalid artifacts output"
        raise PublisherError(message)
    return artifacts == "true"


def _publishable_on_pypi(root: Path) -> bool:
    """Refuse a project that marks itself ``Private :: Do Not Upload``.

    Args:
        root: Repository root.

    Returns:
        False when the project carries that classifier.
    """
    with (root / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream).get("project", {})
    return "Private :: Do Not Upload" not in project.get("classifiers", [])


def _require_custom_action(publish: bool, root: Path) -> None:
    """Require a buildable package and the consumer's own release-publish action.

    Args:
        publish: Whether the project built a Python package.
        root: Repository root.

    Raises:
        PublisherError: When either is missing.
    """
    if not publish:
        message = "Custom publishing requires a buildable Python package"
        raise PublisherError(message)
    action = root / ".github/actions/release-publish"
    if not any((action / name).is_file() for name in ("action.yml", "action.yaml")):
        message = "Custom publishing requires .github/actions/release-publish/action.yml or action.yaml"
        raise PublisherError(message)


def _python_publish(mode: str, buildable: str, endpoint: str, root: Path) -> bool:
    """Decide whether a Python publisher (``pypi``, ``custom`` or ``none``) publishes.

    Args:
        mode: ``RELEASE_PUBLISHER``.
        buildable: The build job's ``buildable`` output.
        endpoint: ``PYPI_REPOSITORY_URL``, or an empty string for PyPI itself.
        root: Repository root.

    Returns:
        True when the release publishes.

    Raises:
        PublisherError: When the endpoint or the custom action is unusable.
    """
    publish = mode != "none" and buildable == "true"
    if mode == "pypi" and publish:
        publish = _publishable_on_pypi(root)
        if publish and endpoint and not valid_endpoint(endpoint):
            message = "Invalid PYPI_REPOSITORY_URL; expected a credential-free HTTPS endpoint"
            raise PublisherError(message)
    if mode == "custom":
        _require_custom_action(publish, root)
    return publish


def validate_publisher(
    mode: str,
    buildable: str,
    endpoint: str,
    tag: str,
    root: Path,
    layer: str | None = None,
    artifacts: str | None = None,
) -> dict[str, str]:
    """Resolve publisher outputs, checking metadata and custom-action availability.

    ``layer`` and ``artifacts`` are the build job's outputs of the same names. Only the
    ``crates`` publisher reads them; the Python publishers decide on ``buildable`` alone.

    Args:
        mode: ``RELEASE_PUBLISHER``; empty means ``pypi``.
        buildable: The build job's ``buildable`` output.
        endpoint: ``PYPI_REPOSITORY_URL``, or an empty string for PyPI itself.
        tag: The release tag.
        root: Repository root.
        layer: The build job's layer.
        artifacts: The build job's ``artifacts`` output.

    Returns:
        The step outputs: ``publisher``, ``should_publish``, ``public_pypi`` and ``version``.

    Raises:
        PublisherError: When any input is invalid.
    """
    mode = mode or "pypi"
    if mode not in {"pypi", "custom", "crates", "none"}:
        message = "RELEASE_PUBLISHER must be pypi, custom, crates, or none"
        raise PublisherError(message)
    if buildable not in {"true", "false"}:
        message = "Missing or invalid buildable output"
        raise PublisherError(message)
    if mode == "crates":
        return {
            "publisher": mode,
            "should_publish": str(_validate_crates(layer, artifacts)).lower(),
            "public_pypi": "false",
            "version": tag.removeprefix("v"),
        }
    publish = _python_publish(mode, buildable, endpoint, root)
    return {
        "publisher": mode,
        "should_publish": str(publish).lower(),
        "public_pypi": str(publish and mode == "pypi" and not endpoint).lower(),
        "version": tag.removeprefix("v"),
    }


def count_distributions(directory: Path, publisher: str) -> Measured:
    """Count the already-built distributions, refusing none, without modifying files.

    A wheel or sdist for the Python publishers; a ``.crate`` for ``crates``. An empty folder is
    an error rather than a zero count: the runner turns that into a skip, which only
    ``--strict`` fails, and this guard must hold without the flag.

    Args:
        directory: The downloaded artifact.
        publisher: The publisher ``validate-publisher`` resolved.

    Returns:
        How many there are.

    Raises:
        PublisherError: When there is none.
    """
    patterns, kind = (("*.crate",), "crate") if publisher == "crates" else (("*.whl", "*.tar.gz"), "wheel or sdist")
    count = sum(p.is_file() for pattern in patterns for p in directory.glob(pattern))
    if not count:
        message = f"Required dist artifact contains no {kind}"
        raise PublisherError(message)
    return Measured(count, "distribution")


@contextmanager
def _fail_closed() -> Iterator[None]:
    """Turn every expected error into a failed task and a GitHub error annotation.

    Yields:
        Nothing; the body runs inside.

    Raises:
        Failed: When the body raised, with a message that quotes no input.
    """
    try:
        yield
    except (KeyError, OSError, ValueError, TypeError, AttributeError) as error:
        message = str(error) if isinstance(error, PublisherError) else MALFORMED
        print(f"::error::{message}")
        # `from None`: the original may quote the value the message deliberately leaves out.
        raise Failed(1, message) from None


def _write_outputs(outputs: Mapping[str, str], root: Path) -> None:
    """Append validated step outputs to ``GITHUB_OUTPUT``.

    Args:
        outputs: The outputs. None are written, and no file is needed, when it is empty.
        root: Repository root, which a relative ``GITHUB_OUTPUT`` is resolved against.
    """
    if not outputs:
        return
    # `newline=""` keeps LF on Windows: a CR would end up inside the last output's value.
    with (root / os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="") as stream:
        stream.writelines(f"{key}={value}\n" for key, value in outputs.items())


@task("validate-publisher", "decide whether and where a GitHub release publishes", section="Release")
def validate_publisher_task(cfg: Config) -> None:
    """Resolve the publisher from the step environment and write the step outputs.

    Reads ``RELEASE_PUBLISHER``, ``PYPI_REPOSITORY_URL``, ``BUILDABLE``, ``TAG`` and, for the
    ``crates`` publisher, ``LAYER`` and ``ARTIFACTS``.

    Args:
        cfg: The resolved config.
    """
    env = os.environ
    with _fail_closed():
        outputs = validate_publisher(
            env["RELEASE_PUBLISHER"],
            env["BUILDABLE"],
            env["PYPI_REPOSITORY_URL"],
            env["TAG"],
            cfg.root,
            layer=env.get("LAYER"),
            artifacts=env.get("ARTIFACTS"),
        )
        _write_outputs(outputs, cfg.root)
        print(f"[INFO] publisher={outputs['publisher']} should_publish={outputs['should_publish']}")


@task("require-distributions", "refuse to publish an artifact holding no distribution", section="Release")
def require_distributions(cfg: Config) -> Measured:
    """Check that ``ARTIFACTS_DIR`` holds something ``RELEASE_PUBLISHER`` can publish.

    Args:
        cfg: The resolved config.

    Returns:
        How many distributions there are.
    """
    with _fail_closed():
        directory = cfg.root / os.environ["ARTIFACTS_DIR"]
        return count_distributions(directory, os.environ.get("RELEASE_PUBLISHER") or "pypi")


@task("validate-artifact-url", "check the public link a custom publisher reports", section="Release")
def validate_artifact_url_task(cfg: Config) -> None:
    """Validate ``ARTIFACT_URL`` and pass it on as a step output; an empty one is fine.

    Args:
        cfg: The resolved config.
    """
    with _fail_closed():
        _write_outputs(validate_artifact_url(os.environ["ARTIFACT_URL"]), cfg.root)
