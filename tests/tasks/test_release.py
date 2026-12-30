"""The publisher guards a GitHub release runs around its publish step.

Ported from rhiza, where they covered the ``release_publish.py`` this module replaces. The
decisions are tested directly; the tasks are tested through the step environment they read.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Measured
from rhiza_task.tasks import release

_VARIABLES = (
    "RELEASE_PUBLISHER",
    "PYPI_REPOSITORY_URL",
    "BUILDABLE",
    "TAG",
    "LAYER",
    "ARTIFACTS",
    "ARTIFACTS_DIR",
    "ARTIFACT_URL",
    "GITHUB_OUTPUT",
)

# Assembled, so the secret scanner does not read a literal credential.
_WITH_CREDENTIALS = "https://" + "user:" + "pass" + "@example.org"


@pytest.fixture(autouse=True)
def step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear every variable the tasks read, so a CI runner's own values cannot leak in.

    Args:
        monkeypatch: pytest's patcher.
    """
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def output(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a valid ``validate-publisher`` environment and an output file with a line in it.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.

    Returns:
        The ``GITHUB_OUTPUT`` file.
    """
    path = cfg.root / "output"
    path.write_text("existing=value\n")
    values = {
        "RELEASE_PUBLISHER": "none",
        "BUILDABLE": "true",
        "PYPI_REPOSITORY_URL": "",
        "TAG": "v1.2.3",
        "GITHUB_OUTPUT": str(path),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return path


@pytest.mark.parametrize(
    ("mode", "buildable", "private"),
    list(itertools.product(("", "pypi", "custom", "none"), ("true", "false"), (True, False))),
)
def test_decisions(tmp_path: Path, mode: str, buildable: str, private: bool) -> None:
    """Every publisher, buildable and private combination decides as documented.

    Args:
        tmp_path: The project.
        mode: The publisher.
        buildable: The build job's output.
        private: Whether the project refuses upload.
    """
    classifier = '"Private :: Do Not Upload"' if private else ""
    (tmp_path / "pyproject.toml").write_text(f"[project]\nclassifiers=[{classifier}]\n")
    action = tmp_path / ".github/actions/release-publish/action.yaml"
    action.parent.mkdir(parents=True)
    action.write_text("name: publisher\n")
    if mode == "custom" and buildable == "false":
        with pytest.raises(release.PublisherError, match="requires a buildable"):
            release.validate_publisher(mode, buildable, "", "v1.2.3", tmp_path)
        return
    expected = mode or "pypi"
    publish = expected != "none" and buildable == "true" and (expected == "custom" or not private)
    assert release.validate_publisher(mode, buildable, "", "v1.2.3", tmp_path) == {
        "publisher": expected,
        "should_publish": str(publish).lower(),
        "public_pypi": str(publish and expected == "pypi").lower(),
        "version": "1.2.3",
    }


def test_a_private_index_is_not_public_pypi(tmp_path: Path) -> None:
    """A valid custom endpoint publishes, but not to public PyPI.

    Args:
        tmp_path: The project.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    outputs = release.validate_publisher("pypi", "true", "https://packages.internal/", "v1.2.3", tmp_path)
    assert (outputs["should_publish"], outputs["public_pypi"]) == ("true", "false")


@pytest.mark.parametrize(
    ("mode", "buildable", "endpoint", "message"),
    [
        ("unknown", "true", "", "RELEASE_PUBLISHER"),
        ("pypi", "", "", "buildable"),
        ("pypi", "true", "http://private.example", "PYPI_REPOSITORY_URL"),
        ("custom", "true", "", "action.yml or action.yaml"),
    ],
)
def test_invalid_configuration(tmp_path: Path, mode: str, buildable: str, endpoint: str, message: str) -> None:
    """Invalid configuration never returns partial outputs.

    Args:
        tmp_path: The project.
        mode: The publisher.
        buildable: The build job's output.
        endpoint: The upload endpoint.
        message: What the error names.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    with pytest.raises(release.PublisherError, match=message):
        release.validate_publisher(mode, buildable, endpoint, "v1.2.3", tmp_path)


@pytest.mark.parametrize("artifacts", ["true", "false"])
def test_crates_follows_the_artifacts_output(tmp_path: Path, artifacts: str) -> None:
    """Crates is decided on ``artifacts``, never on Python's ``buildable``.

    Args:
        tmp_path: The project.
        artifacts: The build job's output.
    """
    assert release.validate_publisher("crates", "false", "", "v1.2.3", tmp_path, "rust", artifacts) == {
        "publisher": "crates",
        "should_publish": artifacts,
        "public_pypi": "false",
        "version": "1.2.3",
    }


@pytest.mark.parametrize("layer", ["python", "go", "", None])
def test_crates_on_any_other_layer_is_an_error(tmp_path: Path, layer: str | None) -> None:
    """Asking for crates.io on another layer is reported, not ignored.

    Args:
        tmp_path: The project.
        layer: The build job's layer.
    """
    with pytest.raises(release.PublisherError, match="requires the Rust layer"):
        release.validate_publisher("crates", "true", "", "v1.2.3", tmp_path, layer, "true")


@pytest.mark.parametrize("artifacts", [None, "", "yes"])
def test_crates_needs_a_valid_artifacts_output(tmp_path: Path, artifacts: str | None) -> None:
    """Without the build's verdict, publishing would be a guess.

    Args:
        tmp_path: The project.
        artifacts: The build job's output.
    """
    with pytest.raises(release.PublisherError, match="artifacts output"):
        release.validate_publisher("crates", "false", "", "v1.2.3", tmp_path, "rust", artifacts)


def test_the_default_publisher_never_publishes_a_rust_release(tmp_path: Path) -> None:
    """crates.io is opt-in: an unset publisher means pypi, which has nothing to upload.

    Args:
        tmp_path: The project.
    """
    outputs = release.validate_publisher("", "false", "", "v1.2.3", tmp_path, "rust", "true")
    assert (outputs["publisher"], outputs["should_publish"]) == ("pypi", "false")


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("https://packages/upload/", True),
        ("https://packages.internal./upload/", True),
        ("https://10.0.0.1/upload/", True),
        ("https://[fd00::1]:8443/upload/", True),
        ("https://packages.example.org/upload/?channel=stable", True),
        (_WITH_CREDENTIALS, False),
        ("https://@example.org", False),
        ("https://bad_host.example.org", False),
        ("https://[invalid]/", False),
        ("https://example.org:65536", False),
        ("https://example.org:0", False),
        ("https://example.org:", False),
        ("https://example.org/\n", False),
        ("https://example.org/a\x7fb", False),
        ("http://example.org", False),
        ("not-a-url", False),
        ("https://" + "a" * 254 + "/", False),
    ],
)
def test_endpoint(url: str, valid: bool) -> None:
    """Endpoint syntax is checked without rejecting private package indexes.

    Args:
        url: The endpoint.
        valid: Whether it is acceptable.
    """
    assert release.valid_endpoint(url) is valid


@pytest.mark.parametrize(
    "url",
    [
        "https://packages.example.org/a%2Fb",
        "https://8.8.8.8/demo",
        "https://[2606:4700:4700::1111]:443/demo",
    ],
)
def test_public_artifact_url_is_returned_unchanged(url: str) -> None:
    """A public link is passed on and never normalised.

    Args:
        url: The link.
    """
    assert release.validate_artifact_url(url) == {"artifact_url": url}


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost",
        "https://example.org.",
        "https://packages.local",
        "https://packages.internal",
        "https://packages.localhost",
        "https://127.0.0.1",
        "https://127.1",
        "https://999.999.999.999",
        _WITH_CREDENTIALS,
        "https://@example.org",
        "https://example.org:65536",
        "https://example.org:0",
        "https://example.org:",
        "https://[invalid]",
        "https://example.org/a%0Ab",
        "https://example.org/%3E",
        "https://example.org/a\x01b",
        "https://example.org/a\x7fb",
        "https://bad_host.example.org",
        "http://example.org",
        "HTTPS://example.org",
    ],
)
def test_unsafe_artifact_url_is_rejected(url: str) -> None:
    """Anything but one public credential-free HTTPS link is refused.

    Args:
        url: The link.
    """
    with pytest.raises(release.PublisherError, match="one public credential-free HTTPS URL"):
        release.validate_artifact_url(url)


def test_validate_publisher_appends_its_outputs(cfg: Config, output: Path) -> None:
    """The outputs follow what ``GITHUB_OUTPUT`` already holds, with LF endings.

    Args:
        cfg: The resolved config.
        output: The output file.
    """
    before = output.read_bytes()
    release.validate_publisher_task(cfg)
    assert output.read_bytes() == before + b"publisher=none\nshould_publish=false\npublic_pypi=false\nversion=1.2.3\n"


def test_validate_publisher_reads_layer_and_artifacts(
    cfg: Config, output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The crates decision comes from ``LAYER`` and ``ARTIFACTS``.

    Args:
        cfg: The resolved config.
        output: The output file.
        monkeypatch: pytest's patcher.
    """
    for name, value in {"RELEASE_PUBLISHER": "crates", "LAYER": "rust", "ARTIFACTS": "true"}.items():
        monkeypatch.setenv(name, value)
    release.validate_publisher_task(cfg)
    assert "publisher=crates\nshould_publish=true\n" in output.read_text()


@pytest.mark.parametrize("contents", [None, "credential = [broken", "project = 1", "[project]\nclassifiers = 1"])
def test_bad_metadata_fails_without_quoting_it(
    cfg: Config,
    output: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    contents: str | None,
) -> None:
    """Missing or malformed metadata fails with the generic message and writes nothing.

    Args:
        cfg: The resolved config.
        output: The output file.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
        contents: The ``pyproject.toml``, or None for no file.
    """
    monkeypatch.setenv("RELEASE_PUBLISHER", "pypi")
    pyproject = cfg.root / "pyproject.toml"
    pyproject.unlink(missing_ok=True)
    if contents is not None:
        pyproject.write_text(contents)
    with pytest.raises(Failed, match=release.MALFORMED):
        release.validate_publisher_task(cfg)
    assert capsys.readouterr().out == f"::error::{release.MALFORMED}\n"
    assert output.read_text() == "existing=value\n"


@pytest.mark.parametrize(
    "body", [release.validate_publisher_task, release.require_distributions, release.validate_artifact_url_task]
)
def test_a_missing_environment_fails(cfg: Config, body: Callable[[Config], Measured | None]) -> None:
    """Each task fails, rather than skips, without its inputs.

    Args:
        cfg: The resolved config.
        body: The task body.
    """
    with pytest.raises(Failed, match=release.MALFORMED):
        body(cfg)


@pytest.mark.parametrize(
    ("publisher", "filename", "message"),
    [
        ("", "demo.whl", None),
        ("pypi", "demo.tar.gz", None),
        ("crates", "demo-1.2.3.crate", None),
        ("pypi", "provenance.intoto.jsonl", "contains no wheel or sdist"),
        ("pypi", None, "contains no wheel or sdist"),
        ("crates", "demo.whl", "contains no crate"),
    ],
)
def test_require_distributions(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, publisher: str, filename: str | None, message: str | None
) -> None:
    """Only a file the resolved publisher can upload counts; a folder never does.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        publisher: The publisher.
        filename: The file in the artifact, or None for none.
        message: The expected error, or None when the artifact is fine.
    """
    folder = cfg.root / "release-dist"
    (folder / "directory.whl").mkdir(parents=True)
    if filename:
        (folder / filename).write_bytes(b"built")
    monkeypatch.setenv("ARTIFACTS_DIR", str(folder))
    monkeypatch.setenv("RELEASE_PUBLISHER", publisher)
    if message is None:
        assert release.require_distributions(cfg) == Measured(1, "distribution")
        return
    with pytest.raises(Failed, match=message):
        release.require_distributions(cfg)


def test_an_empty_artifact_url_needs_no_output_file(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    """A custom publisher may report no link.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setenv("ARTIFACT_URL", "")
    release.validate_artifact_url_task(cfg)


def test_a_valid_artifact_url_is_appended(cfg: Config, output: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A public link becomes a step output.

    Args:
        cfg: The resolved config.
        output: The output file.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setenv("ARTIFACT_URL", "https://example.org/release")
    release.validate_artifact_url_task(cfg)
    assert output.read_text() == "existing=value\nartifact_url=https://example.org/release\n"


def test_a_rejected_artifact_url_is_not_echoed(
    cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The diagnostic never quotes the rejected value.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
        capsys: pytest's output capture.
    """
    monkeypatch.setenv("ARTIFACT_URL", _WITH_CREDENTIALS)
    with pytest.raises(Failed) as failure:
        release.validate_artifact_url_task(cfg)
    assert "example.org" not in capsys.readouterr().out + str(failure.value)


def test_an_unwritable_output_fails(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outputs that cannot be written fail the task; later steps would read them as empty.

    Args:
        cfg: The resolved config.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setenv("ARTIFACT_URL", "https://example.org/release")
    monkeypatch.setenv("GITHUB_OUTPUT", str(cfg.root))
    with pytest.raises(Failed, match=release.MALFORMED):
        release.validate_artifact_url_task(cfg)


@pytest.mark.parametrize(("length", "valid"), [(253, True), (254, False)])
def test_a_host_name_may_have_253_characters(length: int, valid: bool) -> None:
    """The limit DNS sets, on both sides of it.

    Args:
        length: The length of the name.
        valid: Whether it is accepted.
    """
    host = ".".join(["a" * 49] * 6)[: length - 4] + ".com"
    assert len(host) == length
    assert release._valid_hostname(host) is valid
    assert release.valid_endpoint(f"https://{host}/") is valid
