"""The six-layer resolution order, and the three value shapes ``.rhiza/.env`` uses."""

from __future__ import annotations

import re
from dataclasses import fields
from pathlib import Path

import pytest

from rhiza_task.config import Config


def test_defaults_need_no_files(tmp_path: Path) -> None:
    """A repository with no config at all still resolves.

    Args:
        tmp_path: An empty directory.
    """
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "src"
    assert cfg.typechecker == "ty"
    assert cfg.coverage_fail_under == 90


def test_env_file_beats_defaults(tmp_path: Path) -> None:
    """``.rhiza/.env`` overrides the dataclass defaults.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text(
        'SOURCE_FOLDER=lib\nTYPECHECKER=mypy\nRHIZA_CI_OS_MATRIX=["ubuntu-latest","macos-latest"]\n'
    )
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "lib"
    assert cfg.typechecker == "mypy"
    assert cfg.ci_os_matrix == ("ubuntu-latest", "macos-latest")


def test_pyproject_beats_env_file(tmp_path: Path) -> None:
    """``[tool.rhiza-task]`` outranks ``.rhiza/.env``.

    This is the layer that replaces shadowing a template-owned make target, so it has to
    win against the file the template ships.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("SOURCE_FOLDER=lib\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\nsource_folder = "app"\ncoverage_fail_under = 75\n'
    )
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "app"
    assert cfg.coverage_fail_under == 75


def test_rhiza_toml_beats_the_env_file(tmp_path: Path) -> None:
    """``rhiza.toml`` outranks ``.rhiza/.env``.

    The env file is now developer-local -- rhiza ships no ``.rhiza/.gitignore`` to keep it
    tracked -- so the committed neutral file has to win over a machine-local leftover.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("SOURCE_FOLDER=lib\nTYPECHECKER=mypy\n")
    (tmp_path / "rhiza.toml").write_text('source_folder = "app"\ncoverage_fail_under = 75\n')
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "app"
    assert cfg.coverage_fail_under == 75
    assert cfg.typechecker == "mypy"


def test_rhiza_toml_serves_a_repo_with_no_manifest(tmp_path: Path) -> None:
    """A Go module has no manifest to hide a table in, and needs no special case.

    This is the layer's reason to exist: ``go.mod`` is not TOML and holds nothing a tool
    can namespace into, so before this the only committed settings surface a Go repo had
    was the root Makefile -- the very file the shim migration removes.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "go.mod").write_text("module example.com/demo\n\ngo 1.23\n")
    (tmp_path / "rhiza.toml").write_text('source_folder = "cmd"\nrhiza_checks = ["a", "b"]\n')
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "cmd"
    assert cfg.rhiza_checks == ("a", "b")


def test_rhiza_toml_honours_the_pyproject_spelling(tmp_path: Path) -> None:
    """A ``[tool.rhiza-task]`` table in ``rhiza.toml`` is read, and wins over the top level.

    Copying the table across from pyproject is the obvious first thing to try, and silently
    ignoring it would be the worst of the three possible behaviours.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "rhiza.toml").write_text('source_folder = "ignored"\n\n[tool.rhiza-task]\nsource_folder = "app"\n')
    assert Config.load(root=tmp_path).source_folder == "app"


def test_cargo_toml_carries_the_table_too(tmp_path: Path) -> None:
    """``[tool.rhiza-task]`` in ``Cargo.toml`` is read, and outranks ``rhiza.toml``.

    Cargo ignores unknown top-level tables, so the table is as harmless there as the same
    table is in pyproject.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "rhiza.toml").write_text('source_folder = "neutral"\ntests_folder = "t"\n')
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[tool.rhiza-task]\nsource_folder = "crate-src"\n'
    )
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "crate-src"
    assert cfg.tests_folder == "t"


def test_pyproject_beats_cargo_and_the_neutral_file(tmp_path: Path) -> None:
    """In a repo carrying both manifests, pyproject is the last word before the environment.

    Fixed rather than incidental: a Rust crate that grows a Python binding package should
    resolve to the settings the Python-only repo already had.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "rhiza.toml").write_text('source_folder = "neutral"\n')
    (tmp_path / "Cargo.toml").write_text('[tool.rhiza-task]\nsource_folder = "crate-src"\n')
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\nsource_folder = "app"\n'
    )
    assert Config.load(root=tmp_path).source_folder == "app"


def test_unparseable_settings_file_names_itself(tmp_path: Path) -> None:
    """A settings file that is not valid TOML is reported, not skipped.

    An absent file means "nothing to say"; a broken one means a setting the author believes
    is in effect is not, which is exactly the failure the layered resolution exists to make
    impossible to have silently.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "rhiza.toml").write_text("source_folder = \n")
    with pytest.raises(ValueError, match=r"rhiza\.toml is not valid TOML"):
        Config.load(root=tmp_path)


@pytest.mark.parametrize("name", ["rhiza.toml", "pyproject.toml", "Cargo.toml", ".rhiza/.env"])
def test_a_settings_file_that_is_not_utf8_names_itself(tmp_path: Path, name: str) -> None:
    """Python's own message names a byte and not the file (#485).

    Args:
        tmp_path: The repository root.
        name: The settings file.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / name).write_bytes('source_folder = "Jürgen"\n'.encode("cp1252"))
    with pytest.raises(ValueError, match=rf"^{re.escape(Path(name).name)} is not valid UTF-8"):
        Config.load(root=tmp_path)


@pytest.mark.parametrize("name", ["rhiza.toml", "pyproject.toml", "Cargo.toml"])
@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("tool = 1\n", "tool"),
        ('[tool]\nrhiza-task = "strict"\n', "tool.rhiza-task"),
        ("[tool]\nrhiza-task = false\n", "tool.rhiza-task"),
        ("[[tool.rhiza-task]]\nstrict = true\n", "tool.rhiza-task"),
    ],
)
def test_a_settings_table_that_is_not_a_table_is_rejected(tmp_path: Path, name: str, text: str, what: str) -> None:
    """The first was a traceback, and the others were ignored without a word (#485).

    Args:
        tmp_path: The repository root.
        name: The settings file.
        text: What it holds.
        what: The key the message names.
    """
    (tmp_path / name).write_text(text)
    with pytest.raises(ValueError, match=rf"^{re.escape(what)} in {re.escape(name)} must be a table$"):
        Config.load(root=tmp_path)


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("pyproject.toml", "[tool.rhiza-task]\n"),
        ("Cargo.toml", "[tool.rhiza-task]\n"),
        ("rhiza.toml", "[tool.rhiza-task]\n"),
        ("rhiza.toml", ""),
    ],
)
@pytest.mark.parametrize("key", ["coverage_fail_undr", "coverage-fail-undr", "root"])
def test_an_unknown_setting_in_a_committed_file_is_rejected(tmp_path: Path, name: str, header: str, key: str) -> None:
    """A misspelled setting is an error naming the key and the file, not a silent default.

    Dropping it left the coverage floor at 90 in a repository that had asked for 100, on a
    green run (#287). The key is quoted as it was written, so it can be searched for.

    Args:
        tmp_path: The repository root.
        name: The settings file.
        header: The table the setting sits in; empty for ``rhiza.toml``'s top level.
        key: A name that is not a setting.
    """
    (tmp_path / name).write_text(f'{header}source_folder = "src"\n{key} = "100"\n')
    with pytest.raises(ValueError, match=rf"^unknown setting\(s\) in {name}: {key}$"):
        Config.load(root=tmp_path)


def test_unknown_names_outside_the_committed_files_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The dotenv file and the environment carry other tools' names, and stay silent.

    So does another tool's table in ``rhiza.toml``: ``tool`` is a namespace, not a setting.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
        capsys: Captures anything printed while loading.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("RHIZA_NONSENSE=1\nGH_TOKEN=x\n")
    (tmp_path / "rhiza.toml").write_text('source_folder = "lib"\n\n[tool.other]\nkey = 1\n')
    monkeypatch.setenv("RHIZA_COVERAGE_FAIL_UNDR", "100")
    assert Config.load(root=tmp_path).source_folder == "lib"
    assert capsys.readouterr() == ("", "")


def test_environ_beats_pyproject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An environment variable outranks the pyproject table.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\nsource_folder = "app"\n'
    )
    monkeypatch.setenv("SOURCE_FOLDER", "from-env")
    assert Config.load(root=tmp_path).source_folder == "from-env"


def test_empty_environ_value_is_not_an_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An exported empty string leaves the lower layer alone.

    rhiza_ci.yml's ``generate-matrix`` job exports ``RHIZA_CI_OS_MATRIX`` unconditionally
    and sets it to ``''`` for every repository that is not the template's own, expecting
    the consumer's ``.rhiza/.env`` to answer instead. Honouring that empty string would
    hand GitHub a zero-OS matrix and silently delete the test job.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text('RHIZA_CI_OS_MATRIX=["ubuntu-latest","macos-latest"]\n')
    monkeypatch.setenv("RHIZA_CI_OS_MATRIX", "")
    assert Config.load(root=tmp_path).ci_os_matrix == ("ubuntu-latest", "macos-latest")

    monkeypatch.setenv("RHIZA_CI_OS_MATRIX", "   ")
    assert Config.load(root=tmp_path).ci_os_matrix == ("ubuntu-latest", "macos-latest")


def test_empty_env_file_value_is_not_an_override(tmp_path: Path) -> None:
    """An empty assignment in ``.rhiza/.env`` does not shadow the default either.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("SOURCE_FOLDER=\nTYPECHECKER=mypy\n")
    cfg = Config.load(root=tmp_path)
    assert cfg.source_folder == "src"
    assert cfg.typechecker == "mypy"


def test_overrides_beat_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command-line override is the last word, and ``None`` is not an override.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
    """
    monkeypatch.setenv("SOURCE_FOLDER", "from-env")
    assert Config.load(root=tmp_path, source_folder="flag").source_folder == "flag"
    assert Config.load(root=tmp_path, source_folder=None).source_folder == "from-env"


def test_python_version_file_wins(tmp_path: Path) -> None:
    """``.python-version`` outranks a configured ``python_version``.

    It is what uv itself honours, so a second source of truth could only ever disagree.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".python-version").write_text("3.12\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\npython_version = "3.9"\n'
    )
    assert Config.load(root=tmp_path).python_version == "3.12"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("3.13\n3.12\n", "3.13", id="first-of-several"),
        pytest.param("# pinned for CI\n\n  3.12  \n", "3.12", id="comment-and-blank-line"),
        pytest.param("3.12\r\n3.11\r\n", "3.12", id="windows-line-endings"),
        pytest.param("# nothing pinned yet\n", "3.9", id="only-a-comment"),
        pytest.param("", "3.9", id="empty"),
    ],
)
def test_python_version_file_is_read_as_uv_reads_it(tmp_path: Path, text: str, expected: str) -> None:
    """The first version counts, comments do not, and a file naming none is as good as absent (#361).

    Args:
        tmp_path: The repository root.
        text: The contents of ``.python-version``.
        expected: The version the tasks should use.
    """
    (tmp_path / ".python-version").write_bytes(text.encode())
    (tmp_path / "rhiza.toml").write_text('python_version = "3.9"\n')
    assert Config.load(root=tmp_path).python_version == expected


@pytest.mark.parametrize(
    ("var", "field", "raw", "expected"),
    [
        ("RHIZA_CI_OS_MATRIX", "ci_os_matrix", '["ubuntu-latest","macos-latest"]', ("ubuntu-latest", "macos-latest")),
        ("LICENSE_FAIL_ON", "license_fail_on", "GPL;LGPL", ("GPL", "LGPL")),
        ("COVERAGE_FAIL_UNDER", "coverage_fail_under", "95", 95),
        ("DEPLOY_PAGES", "deploy_pages", "false", False),
        ("SOURCE_FOLDER", "source_folder", "lib", "lib"),
    ],
)
def test_every_env_shape_reaches_its_field_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, var: str, field: str, raw: str, expected: object
) -> None:
    """The three shapes that appear in real ``.rhiza/.env`` files, plus scalars.

    Checked through ``Config.load``, the public path that does the coercion, rather than by
    importing the private helper (#224). Each expected value differs from the field's
    default, so a value that was dropped rather than parsed cannot pass. The ``type`` check
    is there because ``True == 1``, so equality alone would let a bool stand in for an int.

    Args:
        tmp_path: The repository root.
        monkeypatch: To set the environment variable.
        var: The variable as a consumer exports it.
        field: The config field it lands in.
        raw: The string as it appears in the file.
        expected: The parsed value.
    """
    monkeypatch.setenv(var, raw)
    value = getattr(Config.load(root=tmp_path), field)
    assert value == expected
    assert type(value) is type(expected)


def test_invalid_typechecker_fails_at_load(tmp_path: Path) -> None:
    """A bad ``typechecker`` fails before any tool is provisioned.

    python.mk validates this in the fourth branch of a shell ``case``, i.e. after the venv
    is built and the gate has begun. Here it cannot get that far.

    Args:
        tmp_path: The repository root.
    """
    with pytest.raises(ValueError, match="typechecker must be"):
        Config.load(root=tmp_path, typechecker="tpye")


@pytest.mark.parametrize("field", ["coverage_fail_under", "docs_coverage_fail_under"])
def test_invalid_coverage_threshold_fails_at_load(tmp_path: Path, field: str) -> None:
    """A coverage threshold outside 0-100 is rejected, and named in the message.

    Parametrised over both floors rather than asserted on one: the validator loops, so a
    test that checked only ``coverage_fail_under`` would pass against a loop that had lost
    the other name from its tuple.

    Args:
        tmp_path: The repository root.
        field: The percentage setting under test.
    """
    with pytest.raises(ValueError, match=f"{field} must be a percentage"):
        Config.load(root=tmp_path, **{field: 900})


@pytest.mark.parametrize("value", ["high", ("90",)])
@pytest.mark.parametrize("field", [f.name for f in fields(Config) if f.type == "int"])
def test_a_non_numeric_value_names_its_setting(tmp_path: Path, field: str, value: object) -> None:
    """A numeric setting that is not a number is reported by name, not by ``int()``'s message.

    The fields come from the dataclass, so a numeric setting added later is covered. The
    tuple is what a TOML array becomes, which ``int`` refuses with ``TypeError`` rather than
    ``ValueError`` (#288).

    Args:
        tmp_path: The repository root.
        field: The numeric setting under test.
        value: Something ``int`` cannot read.
    """
    with pytest.raises(ValueError, match=f"{field} must be a number"):
        Config.load(root=tmp_path, **{field: value})


@pytest.mark.parametrize("layer", ["toml", "dotenv", "environment"])
def test_a_decimal_floor_is_read_in_every_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layer: str) -> None:
    """``85.5`` is a floor in TOML, so it is one in the two string layers as well (#419).

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
        layer: Where the setting is written.
    """
    if layer == "toml":
        (tmp_path / "rhiza.toml").write_text("coverage_fail_under = 85.5\n")
    elif layer == "dotenv":
        (tmp_path / ".rhiza").mkdir()
        (tmp_path / ".rhiza" / ".env").write_text("COVERAGE_FAIL_UNDER=85.5\n")
    else:
        monkeypatch.setenv("COVERAGE_FAIL_UNDER", "85.5")
    assert Config.load(root=tmp_path).coverage_fail_under == 85.5


@pytest.mark.parametrize("field", [f.name for f in fields(Config) if f.name != "root"])
def test_a_table_given_for_a_setting_names_it(tmp_path: Path, field: str) -> None:
    """``[tool.rhiza-task.coverage_fail_under]`` is an error, not an absent setting.

    Tables used to be filtered out on the way in, so the floor stayed at its default on a
    green run (#296). No setting is a table, so every field but ``root`` is tried.

    Args:
        tmp_path: The repository root.
        field: The setting under test.
    """
    (tmp_path / "pyproject.toml").write_text(f"[tool.rhiza-task.{field}]\nvalue = 100\n")
    with pytest.raises(ValueError, match=f"^{field} must be "):
        Config.load(root=tmp_path)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("source_folder = 5", "source_folder must be text (got 5)"),
        ("python_version = 3.13", "python_version must be text (got 3.13)"),
        ("license_fail_on = 5", "license_fail_on must be a list of text (got 5)"),
        ('license_fail_on = ["GPL", 5]', "license_fail_on must be a list of text (got ('GPL', 5))"),
        ("coverage_fail_under = true", "coverage_fail_under must be a number (got True)"),
        ("coverage_fail_under = nan", "coverage_fail_under must be a number (got nan)"),
        ('complexity_max = "15"', "complexity_max must be a number (got '15')"),
        ('deploy_pages = "no"', "deploy_pages must be true or false (got 'no')"),
        ("deploy_pages = 2", "deploy_pages must be true or false (got 2)"),
    ],
)
def test_a_toml_value_of_the_wrong_type_names_its_setting(tmp_path: Path, line: str, message: str) -> None:
    """TOML values arrive typed, so a wrong type is the author's and is reported as such.

    Args:
        tmp_path: The repository root.
        line: The setting as written.
        message: The whole error.
    """
    (tmp_path / "rhiza.toml").write_text(f"{line}\n")
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        Config.load(root=tmp_path)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("RHIZA_CI_OS_MATRIX", "[ubuntu-latest]", "ci_os_matrix is not a valid JSON list (got '[ubuntu-latest]')"),
        ("RHIZA_CI_OS_MATRIX", "[1]", "ci_os_matrix must be a list of text (got (1,))"),
        ("COVERAGE_FAIL_UNDER", "high", "coverage_fail_under must be a number (got 'high')"),
        ("COVERAGE_FAIL_UNDER", "nan", "coverage_fail_under must be a number (got nan)"),
        ("COVERAGE_FAIL_UNDER", "inf", "coverage_fail_under must be a number (got inf)"),
        ("RHIZA_STRICT", "0.5", "strict must be true or false (got '0.5')"),
        ("RHIZA_STRICT", "yes", "strict must be true or false (got 'yes')"),
    ],
)
@pytest.mark.parametrize("layer", ["dotenv", "environment"])
def test_a_string_that_does_not_fit_its_setting_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layer: str, name: str, value: str, message: str
) -> None:
    """The two string layers report a value they cannot read, by the setting's name.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
        layer: Which of the two carries the value.
        name: The variable.
        value: Its raw text.
        message: The whole error.
    """
    if layer == "dotenv":
        (tmp_path / ".rhiza").mkdir()
        (tmp_path / ".rhiza" / ".env").write_text(f"{name}={value}\n")
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        Config.load(root=tmp_path)


@pytest.mark.parametrize(
    ("name", "value", "field", "expected"),
    [
        ("DOCKER_IMAGE", "2024", "docker_image", "2024"),
        ("TEMPLATE_REF", "true", "template_ref", "true"),
        ("GO_FLAGS", "5", "go_flags", ("5",)),
        ("RHIZA_STRICT", "1", "strict", True),
        ("RHIZA_STRICT", "0", "strict", False),
        ("RHIZA_STRICT", "True", "strict", True),
        ("COVERAGE_FAIL_UNDER", "95", "coverage_fail_under", 95),
    ],
)
def test_the_setting_decides_how_a_string_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str, field: str, expected: object
) -> None:
    """Digits are a number only for a numeric setting; an image may be called ``2024``.

    Args:
        tmp_path: The repository root.
        monkeypatch: pytest's patcher.
        name: The variable.
        value: Its raw text.
        field: The setting it reaches.
        expected: What the setting should hold.
    """
    monkeypatch.setenv(name, value)
    assert getattr(Config.load(root=tmp_path), field) == expected


def test_a_fractional_coverage_floor_still_loads(tmp_path: Path) -> None:
    """``coverage_fail_under = 99.5`` worked before types were checked, and coverage takes it.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "rhiza.toml").write_text("coverage_fail_under = 99.5\n")
    assert Config.load(root=tmp_path).coverage_fail_under == 99.5


def test_the_docstring_floor_defaults_to_a_hundred(tmp_path: Path) -> None:
    """Making the floor configurable did not lower it.

    Args:
        tmp_path: The repository root.
    """
    assert Config.load(root=tmp_path).docs_coverage_fail_under == 100


@pytest.mark.parametrize("value", [0, -1])
def test_invalid_complexity_ceiling_fails_at_load(tmp_path: Path, value: int) -> None:
    """A complexity ceiling below 1 is rejected: no block can score less than 1.

    Args:
        tmp_path: The repository root.
        value: A ceiling no block could ever satisfy.
    """
    with pytest.raises(ValueError, match="complexity_max must be at least 1"):
        Config.load(root=tmp_path, complexity_max=value)


def test_a_negative_test_timeout_fails_at_load(tmp_path: Path) -> None:
    """A negative timeout means nothing to pytest-timeout; 0 is its spelling for "off".

    Args:
        tmp_path: The repository root.
    """
    with pytest.raises(ValueError, match="test_timeout must be 0"):
        Config.load(root=tmp_path, test_timeout=-1)
    assert Config.load(root=tmp_path, test_timeout=0).test_timeout == 0


def test_a_root_that_does_not_exist_fails_at_load(tmp_path: Path) -> None:
    """A mistyped ``--root`` is a usage error, not a traceback from inside a task.

    Without this the path reached a task body and surfaced as whatever the first tool did
    with a missing working directory -- ``FileNotFoundError`` from ``subprocess`` for a gate
    that shells out, ``NotADirectoryError`` from ``Path._scandir`` for one that walks.

    Args:
        tmp_path: A directory to hang a non-existent child off, so the path is absolute and
            the test cannot collide with anything real.
    """
    with pytest.raises(ValueError, match="does not exist"):
        Config.load(root=tmp_path / "nope")


def test_a_root_that_is_a_file_fails_at_load(tmp_path: Path) -> None:
    """A root that exists but is a file is a different mistake, and says so.

    Usually a missing ``dirname``, where "does not exist" would be actively misleading --
    the path is right there.

    Args:
        tmp_path: The repository root.
    """
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project]\nname = "d"\nversion = "0"\n')
    with pytest.raises(ValueError, match="is not a directory"):
        Config.load(root=manifest)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_folder", "../../elsewhere"),
        ("tests_folder", "/etc"),
        ("marimo_folder", "docs/../../notebooks"),
    ],
)
def test_folder_escaping_the_root_fails_at_load(tmp_path: Path, field: str, value: str) -> None:
    """A ``*_folder`` pointing outside the repository is rejected, by name.

    The three shapes that reach the same check: a relative climb, an absolute path, and a
    climb hidden behind a descent that ``resolve`` has to normalise before it shows.

    Args:
        tmp_path: The repository root.
        field: The folder setting under test.
        value: The escaping path.
    """
    with pytest.raises(ValueError, match=f"{field} must stay inside"):
        Config.load(root=tmp_path, **{field: value})


def test_folder_inside_the_root_is_accepted(tmp_path: Path) -> None:
    """The containment check does not reject a nested folder, or the root itself.

    Args:
        tmp_path: The repository root.
    """
    cfg = Config.load(root=tmp_path, source_folder="packages/core/src", tests_folder=".")
    assert cfg.path("source_folder") == tmp_path / "packages" / "core" / "src"


@pytest.mark.parametrize("value", [".", "", "docs/..", "../outside", "/outside"])
def test_book_output_must_be_a_folder_inside_the_root(tmp_path: Path, value: str) -> None:
    """``book`` deletes this folder, so the root and anything outside it are refused (#334).

    Args:
        tmp_path: The repository root.
        value: The unsafe output.
    """
    with pytest.raises(ValueError, match="book_output must be a folder inside the repository root"):
        Config.load(root=tmp_path, book_output=value)


@pytest.mark.parametrize(
    ("value", "clash"),
    [
        ("docs", "docs_folder 'docs'"),
        ("docs/guides", "docs_folder 'docs'"),
        ("src/demo", "source_folder 'src'"),
        ("tests", "tests_folder 'tests'"),
        ("scripts", "extra_source_folders 'scripts'"),
        (".git", ".git"),
    ],
)
def test_book_output_must_not_overlap_a_folder_with_sources(tmp_path: Path, value: str, clash: str) -> None:
    """An output equal to or inside a folder of sources would delete them (#334).

    Args:
        tmp_path: The repository root.
        value: The unsafe output.
        clash: What the message names.
    """
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "run.py").write_text("")
    with pytest.raises(ValueError, match=re.escape(f"book_output must not overlap {clash}")):
        Config.load(root=tmp_path, book_output=value, extra_source_folders=("scripts",))


def test_book_output_must_not_contain_a_folder_with_sources(tmp_path: Path) -> None:
    """The overlap is refused from the other side too: an output holding the package.

    Args:
        tmp_path: The repository root.
    """
    with pytest.raises(ValueError, match="book_output must not overlap source_folder"):
        Config.load(root=tmp_path, book_output="packages", source_folder="packages/core/src")


@pytest.mark.parametrize("value", ["_book", "build/site"])
def test_an_ordinary_book_output_is_accepted(tmp_path: Path, value: str) -> None:
    """The default and a nested output load, even where another setting names the root.

    Args:
        tmp_path: The repository root.
        value: The output.
    """
    cfg = Config.load(root=tmp_path, book_output=value, tests_folder=".")
    assert cfg.path("book_output") == tmp_path / value


def test_folders_and_path_resolve(tmp_path: Path) -> None:
    """``folders`` exposes exactly the folder fields, and ``path`` makes them absolute.

    Args:
        tmp_path: The repository root.
    """
    cfg = Config.load(root=tmp_path)
    assert set(cfg.folders) == {
        "source_folder",
        "tests_folder",
        "docs_folder",
        "marimo_folder",
        "docker_folder",
        "paper_folder",
    }
    assert cfg.path("source_folder") == tmp_path / "src"


@pytest.mark.parametrize(
    ("var", "field", "raw", "expected"),
    [
        ("UV_SYNC_ARGS", "uv_sync_args", "--group test", ("--group", "test")),
        ("LICENSE_IGNORE_PACKAGES", "license_ignore_packages", "docutils chardet", ("docutils", "chardet")),
        ("DEPTRY_IGNORE", "deptry_ignore", "--ignore DEP004", ("--ignore", "DEP004")),
        ("MKDOCS_EXTRA_PACKAGES", "mkdocs_extra_packages", "mkdocstrings[python]", ("mkdocstrings[python]",)),
        ("RHIZA_CHECKS", "rhiza_checks", "pkg.a  pkg.b", ("pkg.a", "pkg.b")),
        ("EXTRA_RHIZA_CHECKS", "extra_rhiza_checks", "pkg.a pkg.b", ("pkg.a", "pkg.b")),
        ("LICENSE_FAIL_ON", "license_fail_on", "GPL;LGPL;AGPL", ("GPL", "LGPL", "AGPL")),
        ("RHIZA_CI_OS_MATRIX", "ci_os_matrix", '["ubuntu-latest","macos-latest"]', ("ubuntu-latest", "macos-latest")),
    ],
)
def test_space_separated_list_settings_do_not_splat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    var: str,
    field: str,
    raw: str,
    expected: tuple[str, ...],
) -> None:
    """A ``tuple[str, ...]`` field never holds a ``str``, whatever shape the layer used.

    ``_coerce`` recognises only a JSON array and a ``;``-separated list, so every other
    string used to reach the field as a ``str`` and be splatted one character per argument
    at the call site -- ``uv sync - - g r o u p``. See issue #6.

    Args:
        tmp_path: The repository root.
        monkeypatch: To set the environment variable.
        var: The environment variable a consumer exports.
        field: The config field under test.
        raw: The value as a consumer writes it.
        expected: The tuple the field must hold.
    """
    monkeypatch.setenv(var, raw)
    assert getattr(Config.load(root=tmp_path), field) == expected


def test_env_file_and_pyproject_strings_are_tupled_too(tmp_path: Path) -> None:
    """Layer 2 and a TOML string in layer 3 get the same normalisation as the environment.

    A ``.rhiza/.env`` written for the retired make layer spelled
    ``LICENSE_IGNORE_PACKAGES`` space-separated, and ``[tool.rhiza-task]`` lets a list
    field be written as a plain string.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("LICENSE_IGNORE_PACKAGES=docutils chardet\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\nuv_sync_args = "--group test"\n'
    )
    cfg = Config.load(root=tmp_path)
    assert cfg.license_ignore_packages == ("docutils", "chardet")
    assert cfg.uv_sync_args == ("--group", "test")


@pytest.mark.parametrize(
    ("var", "expected"),
    [
        ("RHIZA_CHECKS", "rhiza_checks"),
        ("RHIZA_RHIZA_CHECKS", "rhiza_checks"),
        ("rhiza_checks", "rhiza_checks"),
        ("rhiza-checks", "rhiza_checks"),
        ("RHIZA_CI_OS_MATRIX", "ci_os_matrix"),
        ("CI_OS_MATRIX", "ci_os_matrix"),
        ("SOURCE_FOLDER", "source_folder"),
        ("NONSENSE", "nonsense"),
        ("RHIZA_NONSENSE", "nonsense"),
    ],
)
def test_key_strips_the_prefix_only_when_a_field_remains(var: str, expected: str) -> None:
    """``RHIZA_CHECKS`` names the ``rhiza_checks`` field, not the unknown ``checks``.

    The prefix is optional, and stripping it unconditionally meant the one field whose own
    name starts with ``rhiza_`` could not be set from the environment at all -- the value
    resolved to a name no field has and was dropped without a word.

    Args:
        var: The variable name as a consumer spells it.
        expected: The field it must resolve to.
    """
    assert Config.field_for(var) == expected


def test_rhiza_checks_is_settable_from_the_env_file(tmp_path: Path) -> None:
    """The short spelling reaches the field through layer 2 as well.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("RHIZA_CHECKS=pkg.a pkg.b\n")
    assert Config.load(root=tmp_path).rhiza_checks == ("pkg.a", "pkg.b")


def test_mkdocs_extra_packages_defaults_to_mkdocstrings(tmp_path: Path) -> None:
    """The default must name mkdocstrings, with no repo configuration at all.

    rhiza's ``book`` bundle enables the plugin for every consumer and has no surface on which
    to install it -- core ships no ``.rhiza/.env``, and a ``book`` + ``go-core`` repo has no
    manifest this reader accepts. This default is the only layer that reaches all of them.

    Args:
        tmp_path: An empty repository root.
    """
    cfg = Config.load(root=tmp_path)
    assert any("mkdocstrings" in spec for spec in cfg.mkdocs_extra_packages), (
        f"mkdocs_extra_packages must default to mkdocstrings; got {cfg.mkdocs_extra_packages!r}"
    )


def test_an_empty_toml_array_overrides_the_default_away(tmp_path: Path) -> None:
    """``mkdocs-extra-packages = []`` must win over the non-empty default.

    TOML is the only layer that can express "none": :func:`_from_env_file` and
    :func:`_from_environ` drop empties to mirror make's ``?=``, which the CI matrix relies
    on. Without this, the default could not be opted out of anywhere.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.0.0"\n\n[tool.rhiza-task]\nmkdocs-extra-packages = []\n'
    )
    assert Config.load(root=tmp_path).mkdocs_extra_packages == ()


def test_an_empty_string_setting_survives_the_manifest(tmp_path: Path) -> None:
    """``pytest-rhiza = ""`` must reach the config, not be defaulted back to the pin.

    The scalar counterpart of the array case above, and the layer that makes the opt-out in
    ``tasks/quality.py``'s ``_provider`` reachable at all: the empty string is how a
    repository says "resolve the checks from my own environment", so a reader that dropped
    it would leave that setting unspellable. The environment cannot say it -- that is the
    empty-is-unset rule, pinned for ``mkdocs_extra_packages`` just below.

    Args:
        tmp_path: The repository root.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.0.0"\n\n[tool.rhiza-task]\npytest-rhiza = ""\n'
    )
    assert Config.load(root=tmp_path).pytest_rhiza == ""


def test_an_empty_env_value_leaves_the_default_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty environment value must not be read as "no packages".

    The documented consequence of the empty-is-unset rule, pinned so the amended
    :func:`_from_env_file` docstring stays true: the manifest is the escape hatch, the
    environment is not.

    Args:
        tmp_path: The repository root.
        monkeypatch: To set the environment variable.
    """
    monkeypatch.setenv("RHIZA_MKDOCS_EXTRA_PACKAGES", "")
    assert Config.load(root=tmp_path).mkdocs_extra_packages != ()


def test_a_list_valued_override_is_tupled(tmp_path: Path) -> None:
    """A caller passing a list gets a tuple, as the TOML readers already produce.

    The string case is make's -- ``LICENSE_FAIL_ON=GPL LGPL`` is one space-separated
    variable -- and is covered above. This is the other shape a ``tuple[str, ...]`` field
    can arrive as: a Python list, from a programmatic caller or a ``--root`` override,
    which must normalise the same way so that no task has to accept both.

    Args:
        tmp_path: pytest's temporary directory.
    """
    cfg = Config(root=tmp_path, license_fail_on=["GPL", "AGPL"], deptry_ignore=["DEP002"])
    assert cfg.license_fail_on == ("GPL", "AGPL")
    assert cfg.deptry_ignore == ("DEP002",)


def test_deploy_pages_defaults_on_and_is_settable_from_every_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``deploy_pages`` defaults true and turns off from TOML, the env file or the environment.

    All three spellings matter for this one. TOML is the documented home, because the whole
    point of the setting is to be *repo-owned* -- the alternative was editing the
    template-owned ``github-book`` workflow stub, which the next sync overwrites. The other
    two matter because a reusable workflow reads the value through the environment, which is
    how a caller keeps an explicit ``deploy-pages: false`` input winning over the file.

    Args:
        tmp_path: The repository root.
        monkeypatch: Used to export ``RHIZA_DEPLOY_PAGES``.
    """
    assert Config.load(root=tmp_path).deploy_pages is True

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n\n[tool.rhiza-task]\ndeploy-pages = false\n'
    )
    assert Config.load(root=tmp_path).deploy_pages is False

    (tmp_path / "pyproject.toml").unlink()
    (tmp_path / ".rhiza").mkdir()
    (tmp_path / ".rhiza" / ".env").write_text("DEPLOY_PAGES=false\n")
    assert Config.load(root=tmp_path).deploy_pages is False

    monkeypatch.setenv("RHIZA_DEPLOY_PAGES", "false")
    assert Config.load(root=tmp_path).deploy_pages is False
