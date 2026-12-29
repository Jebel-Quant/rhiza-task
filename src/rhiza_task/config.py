"""Configuration, and the resolution order that replaces make's ``?=`` and ``+=``.

The make layer builds its settings from three overlapping mechanisms: ``?=`` defaults in
the fragment that owns a setting, ``+=`` accumulation from other fragments
(``DEPTRY_FOLDERS``, ``LICENSE_IGNORE_PACKAGES``, ``RHIZA_CHECKS``), and a repo-owned
Makefile or ``local.mk`` assigning over the top. The precedence is a consequence of
include order, which is why rhiza.mk has to explain that ``-include .rhiza/make.d/*.mk``
comes last and ``-include local.mk`` last of all.

Here the order is explicit and testable, lowest precedence first:

1. The dataclass defaults below.
2. ``.rhiza/.env`` -- kept unchanged, because it is already the file consumers edit and
   the reusable workflows read it too. Now a developer-local channel rather than a
   committed one: rhiza no longer ships ``.rhiza/.gitignore``, whose entire content was
   the ``!.env`` negation that kept this file tracked, so it falls under the shipped
   ``.gitignore``'s ``.env`` rule and a CI checkout never contains it.
3. ``rhiza.toml`` -- the language-neutral settings file, and the only committed one a Go
   module can have: it has no manifest to hide a table in. Read for every project, so a
   polyglot repository has one place to look rather than one per layer.
4. ``[tool.rhiza-task]`` in the language manifest -- ``Cargo.toml``, then
   ``pyproject.toml``. This is the new home for what used to require editing a synced
   ``.mk`` file or shadowing a target. Cargo ignores unknown top-level tables, so the
   table is as harmless there as it is in pyproject.
5. ``RHIZA_*`` (or bare make-style) environment variables.
6. Command-line flags.

Layers 3 and 4 are two files rather than one because neither alone covers the three
language layers: pyproject is Python-only, and a repo that already moved its settings
there should not have to move them again. ``rhiza.toml`` ranks *below* the manifest so
that adding it to a Python repo cannot silently outrank the table already there.

The ``+=`` accumulators do not survive as a mechanism, and do not need to: every one of
them was a bundle contributing something it owned, which the task body can now *derive*
by asking whether the contributing task is registered. See ``tasks/python.py``'s ``deps``
and ``license``.

**This module used to be the one that ranks B on maintainability** -- see issues #153 and
#156, which are worth reading together because the second corrects the first. The blocks
that put it there are ``Config.load``'s six-layer walk and ``_coerce``'s dispatch on value
shape, both flat by choice: the walk *is* the precedence order this docstring spends thirty
lines explaining, and reading it as a sequence of ``raw.update`` calls is the point.

#153 recorded that as deliberate and gated the rank so the figure was read back by something.
#156 found the gate was measuring the wrong thing. radon's MI counts length and comments
count as length, so **writing the note that explained the ceiling moved the figure down** --
1.78 points for 19 lines of prose, with no branch added or removed. Worse, MI's verdict did
not agree with any measure of complexity: it ranked this module B and ``tasks/fences.py`` A,
while fences.py carries *more* blocks at rank B or worse and the same total.

So the ceiling is now an accumulation count -- blocks at CC >= 6, per module -- in
``.github/scripts/accumulation_ceiling.py``, run from ``ci.yml``'s ``gates`` job. It measures
what MI was standing in for and no amount of prose can move it. The rank of this module is no
longer gated at all, which is the honest outcome: it was never the complexity signal it
looked like.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

TYPECHECKERS = ("ty", "mypy", "both")

LAYERS = ("python", "rust", "go")
"""The language layers, in the order :func:`~rhiza_task.spec.lookup` tries them.

Python first because it is the layer a polyglot repository is most likely to have grown
*into* -- a crate or a module that acquires a pyproject has acquired a Python package, and
the gates that package needs are the ones that would otherwise stop running.
"""

LAYER_MANIFESTS = {"python": "pyproject.toml", "rust": "Cargo.toml", "go": "go.mod"}
"""What makes a repository a member of a layer.

The make layer answered this at sync time -- exactly one of python.mk, rust.mk and go.mk
was ever synced into a repo, and `rhiza.mk`'s ``-include`` did the rest. A pinned CLI
carries all three, so the question moves to runtime, and the manifest is the honest
answer: it is what the toolchain itself looks for.
"""

NEUTRAL_RHIZA_CHECKS = (
    "pytest_rhiza.checks.test_readme",
    "pytest_rhiza.checks.test_release_tags",
    "pytest_rhiza.checks.test_readme_validation",
)
"""The checks every repository gets, whatever it is written in."""

LAYER_RHIZA_CHECKS = {
    "python": ("pytest_rhiza.checks.test_pyproject", "pytest_rhiza.checks.test_docstrings"),
    "rust": ("pytest_rhiza.checks.test_cargo_toml",),
    "go": ("pytest_rhiza.checks.test_go_module",),
}
"""What each layer contributes, enumerated rather than globbed.

pytest-rhiza ships all three layers' modules in one distribution, so
``--pyargs pytest_rhiza.checks`` would collect checks that cannot pass -- ``test_go_module``
against a Python project asserts a ``go.mod`` that is not there. In the make layer each
language fragment appended its own with ``RHIZA_CHECKS +=``; here the accumulator is
replaced by the same derivation the ``+=`` was standing in for, from the layer set rather
than from include order.
"""

DEFAULT_RHIZA_CHECKS = NEUTRAL_RHIZA_CHECKS + LAYER_RHIZA_CHECKS["python"]
"""The Python resolution, kept as a name because it is the set consumers know.

This is jointview's ``RHIZA_CHECKS`` list, promoted from a shadowed make variable to a
default: the 60-line override in its Makefile exists only because the make layer had
nowhere else to put it.
"""


def rhiza_checks_for(layers: Sequence[str]) -> tuple[str, ...]:
    """Return the check set for a repository's layers.

    Args:
        layers: The active layers.

    Returns:
        The neutral checks followed by each layer's own, in layer order, deduplicated.
    """
    checks = list(NEUTRAL_RHIZA_CHECKS)
    for layer in layers:
        checks += [c for c in LAYER_RHIZA_CHECKS.get(layer, ()) if c not in checks]
    return tuple(checks)


def detect_layers(root: Path) -> tuple[str, ...]:
    """Return the language layers a repository belongs to, by its manifests.

    Args:
        root: Repository root.

    Returns:
        The layers whose manifest is present, in :data:`LAYERS` order; ``("python",)``
        when a repository has none, because that is what every gate assumed before there
        was a choice, and a repo with no manifest at all has nothing for another layer's
        gates to measure either.
    """
    found = tuple(layer for layer in LAYERS if (root / LAYER_MANIFESTS[layer]).is_file())
    return found or ("python",)


DEFAULT_CI_OS_MATRIX = ("ubuntu-latest",)
"""The OS every consumer gets unless it asks for more.

Named rather than inlined because two callers need the same value: the field default
below, and the floor in ``rhiza-task ci-os-matrix`` that stops an explicitly empty
setting reaching GitHub as a zero-job matrix.
"""


@dataclass
class Config:
    """Resolved settings for one repository.

    Field names are the lowercased make variables, so the mapping to what a consumer
    already knows stays one-to-one and greppable.
    """

    source_folder: str = "src"
    # More Python the Python gates measure alongside `source_folder` (#272). `source_folder`
    # stays *the* package -- `layers`, `dist-check` and the import walk still mean that one
    # -- while `typecheck`, `security`, `deps`, `docs-coverage`, `complexity`, `semgrep`,
    # the coverage floor and `rhiza-test`'s doctests read `source_folders` below and so
    # measure these too. It exists because a repository shipping Python outside its package
    # (jebel-quant/rhiza's release scripts under `bundles/`) had that code under ruff alone
    # while every gate reported green.
    #
    # Empty by default, and then every task's argument vector is exactly what it was. Every
    # entry is validated at load rather than guarded per task: an entry is always an explicit
    # claim -- there is no default to tolerate the absence of, as there is for `src` -- so a
    # typo or a folder holding no Python fails loudly instead of narrowing a gate in silence.
    extra_source_folders: tuple[str, ...] = ()
    tests_folder: str = "tests"
    # The prose documentation tree, which ``docs-examples`` checks the fenced examples in.
    # A setting rather than a literal ``docs`` for the reason every other folder here is
    # one: ``marimo_folder`` and ``paper_folder`` already default to paths *inside* it, so a
    # repo that keeps its documentation somewhere else would otherwise have to move two
    # settings and hardcode the third.
    docs_folder: str = "docs"
    marimo_folder: str = "docs/notebooks"
    book_output: str = "_book"
    python_version: str = "3.13"

    coverage_fail_under: int = 90

    # The floor ``docs-coverage`` hands interrogate. 100 because a docstring is present or
    # it is not -- unlike a line of code, which can be covered by a test that asserts
    # nothing -- so there is no honest reason to aim lower in a repo starting from scratch.
    #
    # A setting rather than the literal it was, because the repos adopting this are not
    # starting from scratch. A codebase arriving at 89% has one gate it cannot pass and no
    # way to say so, and the two answers left were both worse than a number: write
    # docstrings for every nested helper in one sitting, or shadow the whole recipe in
    # ``local.mk`` -- which is CI-invisible, so the gate then passes locally and fails in
    # CI. Both were observed on the same upgrade; see jebel-quant/rhiza#1654.
    #
    # Lowering it is a ratchet to raise again, not a destination. The default is unchanged,
    # so a repo that says nothing is gated exactly as before.
    docs_coverage_fail_under: int = 100

    # The ceiling the ``complexity`` gate enforces, as radon's own cyclomatic-complexity
    # number rather than its A-F rank. A number and not a rank because rank C spans 11-20,
    # which is too coarse to hold a decision: this repository's four deliberate C blocks
    # sit at 12-14, and a gate that accepted the whole of C would accept 20 without anyone
    # choosing it. 15 is what src/rhiza_task/config.py's own note commits to.
    #
    # Above the default rather than at it is the normal case for a consumer: 15 is a
    # ceiling for a codebase that already argues its C blocks in comments, and a repo that
    # does not should either raise it or not run the gate.
    complexity_max: int = 15

    # The per-test timeout, in seconds, that ``test``, ``coverage`` and ``test-lowest`` pass as
    # ``--timeout``. It lived in the template's pytest.ini as ``timeout = 60`` until
    # jebel-quant/rhiza#1832, and that was the wrong home: the key means something only to
    # pytest-timeout, which only these tasks inject, so a bare ``uv run pytest`` warned about
    # an unknown option and ran with no timeout -- and the ini could never adopt
    # ``--strict-config``, which turns that warning into an error. The flag goes where the
    # plugin is provisioned. 0 disables it, which is pytest-timeout's own meaning for 0.
    test_timeout: int = 60

    # The ref ``update`` moves .rhiza/template.yml to, e.g. ``v1.8.0``. Empty means "sync at
    # the ref the file already names", which is the re-sync case rather than the upgrade one.
    #
    # A setting and not a flag because a task body takes a Config and nothing else -- see
    # spec.Task.run. That is not a workaround: the environment layer already spells it
    # (``TEMPLATE_REF=v1.8.0 rhiza-task update``), and a repo pinning its next target in
    # pyproject.toml is a use the flag would not have served.
    template_ref: str = ""

    # ty | mypy | both. ``both`` runs ty and then mypy, and either one failing fails the gate:
    # a ty failure stops the run before mypy. python.mk differed, masking ty's exit status
    # behind mypy's, and jointview set ``ty`` in .rhiza/.env for that reason. The shell
    # ``case`` whose fourth branch validated this is replaced by __post_init__, so a typo now
    # fails before any tool is provisioned rather than after.
    typechecker: str = "ty"

    # What ``typecheck`` provisions each checker *as*: appended to the checker's own name, so
    # `==0.0.78` becomes `--with ty==0.0.78`. The shape `zensical_version` already uses, and
    # an empty value means the bare name -- whatever is newest, which is what both settings
    # replace.
    #
    # Both checkers are pinned. ty is 0.0.x and its diagnostics change between patch
    # releases, so an unpinned `--with ty` makes the verdict a fact about the day the job
    # ran: a consumer migrating to this CLI saw one warning locally, where the project's lock
    # supplied ty 0.0.18 for `--with ty` to reuse, and twenty-four errors on a runner that had
    # no ty to reuse -- same commit, different checker. See jebel-quant/rhiza-task#170.
    #
    # mypy used to float, on the argument that a post-1.0 checker moves slowly enough that a
    # pin would mostly buy staleness. mypy 2.5.0 disproved it: its sharper numpy inference
    # turned `mypy --strict` red on three unchanged consumers (basanos, jquantstats,
    # quadprog) the first time their CI ran after the release. `--strict` makes every new
    # inference a possible new error, so the same test applies to it as to ty (#281).
    #
    # Moving the pin is a deliberate edit here, like the `pytest-benchmark` pin in
    # tasks/extras.py: both are places where the tool's *output* is the gate's meaning, so
    # what version produced it is part of the gate. A consumer wanting a different ty sets
    # this rather than forking the task; one wanting the newest sets it empty, which is a
    # manifest-only spelling for the reason `pytest_rhiza` above documents -- `_from_environ`
    # and `_from_env_file` drop an empty value as unset, and only TOML tells an empty string
    # from an absent key.
    #
    # bandit is pinned for the same reason as ty, through `bandit_version`, which `security`
    # hands to `uvx --from`. New checks arrive in bandit's *minor* releases, and `security`
    # runs `-ll`, so a new check at MEDIUM or above can turn an unchanged repository red the
    # day it ships. That is #170's green-to-red overnight with a different tool (#242).
    #
    # The other five gate tools are pinned the same way (jebel-quant/rhiza#2003). #242 had left
    # them floating, one reason each, on the argument that a new release was unlikely to change
    # a verdict. Unlikely is not a guarantee, and a release can also fail to install or change
    # its flags; either way an unchanged repository turns red without a commit anywhere.
    #
    # - deptry (`deps`): a new rule code is a new finding.
    # - pip-licenses (`license`): held at 5.x on purpose. 6.x refuses many patch releases of
    #   the Pythons consumers run (3.11.0 to 3.11.14, 3.13.0), so do not bump it blindly.
    # - interrogate (`docs-coverage`), radon (`complexity`) and semgrep (`semgrep`): the
    #   threshold or rules are ours or the repository's, but the tool does the measuring.
    #
    # prek (`fmt`) still floats: it only runs hooks, and every hook's version comes from the
    # repository's own `.pre-commit-config.yaml`, so that verdict is pinned where the consumer
    # pins it.
    ty_version: str = "==0.0.78"
    mypy_version: str = "==2.5.0"
    bandit_version: str = "==1.9.4"
    deptry_version: str = "==0.25.1"
    interrogate_version: str = "==1.7.0"
    pip_licenses_version: str = "==5.5.5"
    radon_version: str = "==6.0.1"
    semgrep_version: str = "==1.190.0"

    # Matched as substrings -- see ``--partial-match`` in the ``license`` task.
    license_fail_on: tuple[str, ...] = ("GPL", "LGPL", "AGPL")
    license_ignore_packages: tuple[str, ...] = ()

    deptry_ignore: tuple[str, ...] = ()

    # rust.mk's CARGO_FLAGS and go.mk's GO_FLAGS / GO_TEST_FLAGS. `-race` and `-shuffle=on`
    # are go.mk's default: the Go idiom for a CI run, and the flag that catches tests
    # depending on declaration order.
    cargo_flags: tuple[str, ...] = ()
    go_flags: tuple[str, ...] = ()
    go_test_flags: tuple[str, ...] = ("-race", "-shuffle=on")
    # Non-empty on purpose, and it pairs with ``zensical_version`` below: this setting is
    # the other half of "what the book gate provisions", and only one half was ever set.
    #
    # rhiza's ``book`` bundle ships ``docs/mkdocs-base.yml`` with ``mkdocstrings`` enabled
    # unconditionally, and every consumer inherits it via ``INHERIT``. With this empty,
    # ``book`` invoked ``uvx zensical build`` with no ``--with``, and zensical refused:
    #
    #     Error: mkdocstrings plugin is enabled, but mkdocstrings is not installed.
    #
    # So the bundle shipped a config that could not build with its own default. The default
    # belongs here rather than in the bundle because a bundle has nowhere to put it: core
    # ships no ``.rhiza/.env`` (jebel-quant/rhiza#1545 deleted it), ``pyproject.toml`` is
    # repo-owned, and ``_from_manifest`` reads only pyproject/Cargo -- so a ``book`` +
    # ``go-core`` repo has no TOML surface at all. This is the one layer every consumer has.
    #
    # A repo that wants no plugins sets ``mkdocs-extra-packages = []`` in its manifest.
    # That is TOML-only, deliberately -- see :func:`_from_env_file`.
    mkdocs_extra_packages: tuple[str, ...] = ("mkdocstrings[python]",)

    # The five bundle-owned fragments' settings. docker.mk's DOCKER_FOLDER was a `:=`
    # rather than a `?=` -- not configurable at all -- and paper.mk hard-coded the
    # PRESENTATION.md equivalent; both are ordinary settings here, because there is no
    # longer a cost to making one.
    docker_folder: str = "docker"
    # Empty rather than a computed default: docker.mk's `?= $(shell basename $(CURDIR))`
    # cannot be spelled as a dataclass default, and resolving it in the task body keeps
    # `rhiza-task print docker_image` honest about the setting being unset.
    docker_image: str = ""
    paper_folder: str = "docs/paper"
    presentation_file: str = "PRESENTATION.md"
    # Unpinned, because `npm install -g @marp-team/marp-cli` was too: presentation.mk
    # installed whatever latest resolved to. Set it to `@marp-team/marp-cli@4.2.3` to pin.
    marp_package: str = "@marp-team/marp-cli"
    zensical_version: str = ">=0.0.36"
    uv_sync_args: tuple[str, ...] = ("--all-extras", "--all-groups")
    ci_os_matrix: tuple[str, ...] = DEFAULT_CI_OS_MATRIX

    # Whether rhiza's reusable book workflow publishes to GitHub Pages. No task here reads
    # it -- `ci_os_matrix` already had that shape, and for the same reason: a workflow needs
    # a *repo-owned* answer, and this is the only config surface every consumer has.
    #
    # The alternative was the one it replaces. `rhiza_book.yml` takes a `deploy-pages`
    # input, so the choice could only be spelled in the caller -- which for a rhiza consumer
    # is the `github-book` bundle's workflow stub, a template-owned file. Editing it works,
    # is reviewed, is merged, and is overwritten by the next sync; rhiza-hooks'
    # `check-managed-files` now refuses the commit outright. So the toggle existed and had
    # nowhere to live short of excluding the file from management.
    #
    # Defaults true, which is what the input already defaulted to: a repo that says nothing
    # deploys exactly as before.
    deploy_pages: bool = True

    # Pinned to a tag rather than a branch: a gate that moves under you is not a gate.
    #
    # Set it **empty** and `rhiza-test` passes no `--with` at all, resolving pytest-rhiza
    # from the project environment instead -- the way to try an unreleased check against a
    # real subject without publishing one first. Like `mkdocs_extra_packages` above, that is
    # a manifest-only spelling: `_from_environ` and `_from_env_file` drop an empty value as
    # unset, and only TOML tells an empty string from an absent key. See
    # `tasks/quality.py`'s `_provider`, which also records why `"."` is not the shorthand it
    # looks like.
    pytest_rhiza: str = "pytest-rhiza @ git+https://github.com/Jebel-Quant/pytest-rhiza@v0.7.2"

    # Both are empty by default and filled in `_validate_layers`, because both depend on
    # the repository rather than on a constant: the layers come from the manifests present,
    # and the check set follows from the layers. Setting either explicitly -- in
    # pyproject.toml, or RHIZA_LAYERS=rust -- switches detection off for that field, which
    # is what a repository carrying two manifests and wanting one gate set needs.
    layers: tuple[str, ...] = ()
    rhiza_checks: tuple[str, ...] = ()

    # Turns Skip into failure. The answer to jointview's own complaint about "a green gate
    # measuring nothing": set it in CI and a missing folder is a red build rather than a
    # yellow line nobody reads.
    strict: bool = False

    root: Path = field(default_factory=Path.cwd)

    # A flat sequence of calls, one per group of settings, and so A (1). It was C (13) --
    # one branch per validated field -- carrying a comment that named **C (15)** as the
    # point where the flat form stopped paying for itself, and per-group helpers as the
    # answer. #124 honoured that ceiling at two branches of headroom instead of waiting for
    # `rhiza-task complexity` to report it, and the shape below is the one that comment
    # named: the readable one-field-per-step order survives, each step just bounded.
    #
    # The helpers are **methods**, which the `Guard`/`_clauses` precedent would have argued
    # against -- on the grounds that radon scores a class as the *sum* of its methods, so a
    # new method relocates the figure rather than reducing it. That premise is wrong: radon
    # scores a class as the **mean** of its methods, so a small method *lowers* it. A
    # two-method probe under `uvx radon cc -s` is the check -- a lone method of 5 scores its
    # class 6, and adding a second of 1 scores it 4 -- and `Config` here went B (6) -> A (4)
    # rather than up. What survives of that precedent is the *other* half, which was never
    # about radon: `_clauses` is a module-level generator because it needs no `self` and
    # because laziness preserves the guards' evaluation order. These five need `self` and
    # have no order to protect, so they are methods.
    def __post_init__(self) -> None:
        """Normalise the list fields, then validate the enumerated and numeric ones.

        Each step is a helper, so this method's own branch count is zero and the ceiling the
        history above describes no longer applies to it. A new validated setting adds a call
        here and its branches to its own helper -- which is what makes "one branch per
        validated setting" stop being an open-ended growth rule.

        Raises:
            ValueError: When a value is not of its field's type,
                ``typechecker`` is not one of ty, mypy, both, either of
                ``coverage_fail_under`` and ``docs_coverage_fail_under`` is outside 0-100,
                ``complexity_max`` is below 1, ``test_timeout`` is negative,
                ``layers`` names a layer that does not exist, :attr:`root` is not an
                existing directory, a ``*_folder`` escapes it, or ``book_output`` names a
                folder ``book`` must not delete. Each helper below raises
                for its own settings and documents the message it uses.
        """
        self._coerce_sequence_fields()
        # Before every other check, because each of those assumes a value of its field's type.
        self._validate_types()
        self._validate_layers()
        self._validate_typechecker()
        self._validate_coverage()
        self._validate_complexity_max()
        self._validate_test_timeout()
        # Order matters, and only between these two: `_validate_folders` asks whether a
        # setting escapes the root, which presupposes there is a root to escape.
        self._validate_root()
        self._validate_folders()
        self._validate_extra_source_folders()
        self._validate_book_output()

    def _coerce_sequence_fields(self) -> None:
        """Turn a ``str`` or ``list`` on a ``tuple[str, ...]`` field into a tuple.

        :func:`_coerce` splits only the two shapes that announce themselves -- a JSON array
        and a ``;``-separated list. Everything else it leaves as a ``str``, and a ``str``
        reaching a ``tuple[str, ...]`` field is splatted one *character* per argument at the
        call site: ``UV_SYNC_ARGS="--group test"`` became ``uv sync - - g r o u p``.

        A TOML string and a keyword argument never pass through :func:`_coerce`, so this is
        the one place that sees them all. Splitting on whitespace is the make layer's own format -- python.mk
        documented ``LICENSE_IGNORE_PACKAGES`` as space-separated and ``RHIZA_CHECKS``
        accumulated space-separated module names -- so a ``.rhiza/.env`` written for make
        keeps working, as does the ``UV_SYNC_ARGS`` that rhiza's synced
        ``.devcontainer/bootstrap.sh`` exports.
        """
        for f in fields(self):
            if str(f.type).replace(" ", "") != "tuple[str,...]":
                continue
            value = getattr(self, f.name)
            if isinstance(value, str):
                object.__setattr__(self, f.name, tuple(value.split()))
            elif isinstance(value, list):
                object.__setattr__(self, f.name, tuple(value))

    def _validate_types(self) -> None:
        """Reject a value that is not of its field's type, naming the field.

        The annotations are not enforced at runtime, and a value of the wrong type used to
        go wrong wherever it was first used: ``source_folder = 5`` was a ``TypeError`` from
        :mod:`pathlib`, and ``license_fail_on = 5`` one from the ``license`` task (#296).

        Raises:
            ValueError: When a value does not fit its field.
        """
        for name, kind in _FIELD_TYPES.items():
            value = getattr(self, name)
            if kind in _TYPE_CHECKS and not _TYPE_CHECKS[kind][1](value):
                msg = f"{name} must be {_TYPE_CHECKS[kind][0]} (got {value!r})"
                raise ValueError(msg)

    def _validate_layers(self) -> None:
        """Default :attr:`layers` and :attr:`rhiza_checks` from the repository, then check them.

        Both are empty by default and filled here, because both depend on the repository
        rather than on a constant. Setting either explicitly switches detection off for that
        field, which is what a repository carrying two manifests and wanting one gate set
        needs -- so the defaulting is conditional and the membership check is not.

        Raises:
            ValueError: When ``layers`` names a layer that does not exist.
        """
        if not self.layers:
            object.__setattr__(self, "layers", detect_layers(self.root))
        unknown = [layer for layer in self.layers if layer not in LAYERS]
        if unknown:
            msg = f"unknown layer(s) {', '.join(unknown)}; known: {', '.join(LAYERS)}"
            raise ValueError(msg)
        if not self.rhiza_checks:
            object.__setattr__(self, "rhiza_checks", rhiza_checks_for(self.layers))

    def _validate_typechecker(self) -> None:
        """Reject a :attr:`typechecker` outside the enumerated set.

        Raises:
            ValueError: When ``typechecker`` is not one of ty, mypy, both.
        """
        if self.typechecker not in TYPECHECKERS:
            msg = f"typechecker must be one of {', '.join(TYPECHECKERS)} (got {self.typechecker!r})"
            raise ValueError(msg)

    def _validate_coverage(self) -> None:
        """Reject a coverage floor that is not a percentage.

        Both floors are checked in one loop rather than in two helpers, because they are
        the same validation and not merely a similar one: whatever a third percentage
        setting turns out to be, it joins the tuple and adds no branch here. That is the
        ceiling this helper commits to -- a name, never an ``if``.

        Raises:
            ValueError: When ``coverage_fail_under`` or ``docs_coverage_fail_under`` is
                outside 0-100.
        """
        for name in ("coverage_fail_under", "docs_coverage_fail_under"):
            value = getattr(self, name)
            if not 0 <= value <= 100:
                msg = f"{name} must be a percentage (got {value!r})"
                raise ValueError(msg)

    def _validate_complexity_max(self) -> None:
        """Reject a :attr:`complexity_max` below 1.

        A ceiling of 0 would fail every block including the empty ones, which is a typo
        rather than a very strict policy.

        Raises:
            ValueError: When ``complexity_max`` is below 1.
        """
        if self.complexity_max < 1:
            msg = f"complexity_max must be at least 1 (got {self.complexity_max!r})"
            raise ValueError(msg)

    def _validate_test_timeout(self) -> None:
        """Reject a negative :attr:`test_timeout`.

        0 is allowed and means no timeout, as it does to pytest-timeout. A negative value has
        no meaning there, and is a typo rather than a policy.

        Raises:
            ValueError: When ``test_timeout`` is negative.
        """
        if self.test_timeout < 0:
            msg = f"test_timeout must be 0 (off) or a number of seconds (got {self.test_timeout!r})"
            raise ValueError(msg)

    def _validate_root(self) -> None:
        """Reject a :attr:`root` that is not an existing directory.

        Every other setting is validated here and this one was not, so a mistyped ``--root``
        travelled all the way into a task body and surfaced as whatever the first tool did
        with a working directory that is not there: ``FileNotFoundError`` from
        ``subprocess._execute_child`` for a gate that shells out, ``NotADirectoryError`` from
        ``Path._scandir`` for one that walks the tree. Both are tracebacks through a private
        stdlib frame, and neither names the flag the user got wrong.

        The two cases are separated because they are different mistakes: a path that is not
        there is usually a typo, and a path that is a file is usually a missing ``dirname``.

        Deliberately not folded into :meth:`_validate_folders`. That method asks whether a
        *setting* escapes the root, which presupposes there is a root to escape -- so this
        has to run first, and merging them would make one message answer two questions.

        Raises:
            ValueError: When ``root`` does not exist, or exists and is not a directory.
        """
        if not self.root.is_dir():
            reason = "is not a directory" if self.root.exists() else "does not exist"
            msg = f"root {str(self.root)!r} {reason}"
            raise ValueError(msg)

    def _validate_folders(self) -> None:
        """Reject a ``*_folder`` setting that resolves outside :attr:`root`.

        Not a sandbox: the folder settings arrive from ``.rhiza/.env``, ``rhiza.toml``, the
        manifest and the environment, which sit at the same trust level as the code they
        configure. It is the containment the enumerated fields above already get.
        ``SOURCE_FOLDER=../../elsewhere`` silently points a gate at a different checkout,
        and that is a typo far more often than an intention -- so it should say the field's
        name rather than run and report on somebody else's tree.

        Both sides are resolved because ``root`` itself is routinely a symlink -- macOS
        ``/tmp``, and every :func:`tempfile.mkdtemp` under it -- and comparing a resolved
        child against an unresolved parent would reject every folder in such a checkout.

        Raises:
            ValueError: When a folder setting escapes ``root``.
        """
        root = self.root.resolve()
        for name, value in self.folders.items():
            if not (root / value).resolve().is_relative_to(root):
                msg = f"{name} must stay inside the repository root (got {value!r})"
                raise ValueError(msg)

    def _validate_extra_source_folders(self) -> None:
        """Reject an :attr:`extra_source_folders` entry a Python gate could not measure.

        Three ways an entry can measure nothing, each named in its own message: it escapes
        the root (the containment :meth:`_validate_folders` gives the ``*_folder`` fields),
        it is not a directory, or it holds no ``*.py`` -- the case ``PYTHON_SOURCE`` closes
        for ``source_folder`` (#236), here at load because the entry is never a default.

        And a fourth way it can break a gate instead (#274): an entry equal to, inside, or
        containing ``source_folder`` or an earlier entry. Every gate is handed the same file
        twice, and mypy stops with *source file found twice under different module names* --
        loud, but at gate time and without naming the setting, so it is refused here.

        Raises:
            ValueError: When an entry escapes ``root``, is not a directory, holds no
                ``*.py``, or overlaps ``source_folder`` or another entry.
        """
        root = self.root.resolve()
        claimed = {f"source_folder {self.source_folder!r}": (root / self.source_folder).resolve()}
        for value in self.extra_source_folders:
            target = (root / value).resolve()
            if not target.is_relative_to(root):
                problem = "must stay inside the repository root"
            elif not target.is_dir():
                problem = "is not a directory"
            elif not any(target.rglob("*.py")):
                problem = "holds no *.py"
            elif clash := _overlap(target, claimed):
                problem = f"overlaps {clash}"
            else:
                claimed[f"entry {value!r}"] = target
                continue
            msg = f"extra_source_folders entry {value!r} {problem}"
            raise ValueError(msg)

    def _validate_book_output(self) -> None:
        """Reject a :attr:`book_output` that ``book`` could not safely delete.

        Stricter than :meth:`_validate_folders`, because the other folders are read and this
        one is *removed* before every build. ``.`` deleted the whole repository, ``.git``
        included; ``docs`` deleted the pages the build was about to read, and reported ok
        (#334).

        Raises:
            ValueError: When ``book_output`` is the root, escapes it, or overlaps ``.git`` or
                a folder another setting names.
        """
        root = self.root.resolve()
        output = (root / self.book_output).resolve()
        if output == root or not output.is_relative_to(root):
            problem = "must be a folder inside the repository root"
        elif clash := _overlap(output, self._kept_folders(root)):
            problem = f"must not overlap {clash}, because `book` deletes it before building"
        else:
            return
        msg = f"book_output {problem} (got {self.book_output!r})"
        raise ValueError(msg)

    def _kept_folders(self, root: Path) -> dict[str, Path]:
        """Return the folders a build must not delete, labelled for a message.

        A setting that names the root itself is left out. ``tests_folder = "."`` is allowed,
        and everything is inside the root, so keeping it would refuse every output.

        Args:
            root: The resolved repository root.

        Returns:
            Resolved folders, by the label a message names them with.
        """
        named = [*self.folders.items(), *(("extra_source_folders", value) for value in self.extra_source_folders)]
        kept = {f"{name} {value!r}": (root / value).resolve() for name, value in named}
        return {".git": root / ".git"} | {label: path for label, path in kept.items() if path != root}

    @property
    def source_folders(self) -> tuple[str, ...]:
        """Return :attr:`source_folder` followed by :attr:`extra_source_folders`.

        What the Python gates measure. With no extras it is the one-element tuple, so a
        vector built from it is the vector built from ``source_folder`` alone.

        Returns:
            The folders, ``source_folder`` first.

        Examples:
            >>> import tempfile
            >>> from pathlib import Path
            >>> with tempfile.TemporaryDirectory() as tmp:
            ...     (Path(tmp) / "scripts").mkdir()
            ...     _ = (Path(tmp) / "scripts" / "run.py").write_text("")
            ...     Config(root=Path(tmp)).source_folders
            ...     Config(root=Path(tmp), extra_source_folders=("scripts",)).source_folders
            ('src',)
            ('src', 'scripts')
        """
        return (self.source_folder, *self.extra_source_folders)

    @property
    def folders(self) -> dict[str, str]:
        """Return the folder settings, for :meth:`~rhiza_task.spec.Guard.check`.

        Returns:
            Mapping of field name to configured relative path.
        """
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name.endswith("_folder")}

    def path(self, folder_field: str) -> Path:
        """Resolve a folder field to an absolute path.

        No containment check here: :meth:`_validate_folders` did it once at construction,
        so every field this resolves is already known to stay under ``root``.

        Args:
            folder_field: A field name such as ``source_folder``.

        Returns:
            The absolute path.
        """
        # The annotation is load-bearing under `mypy --strict`: `getattr` is typed to return
        # `Any`, `Path / Any` is `Any` too, and returning that from a `-> Path` function is
        # what `no-any-return` reports. Naming the type here is also the honest spelling --
        # every field this reaches ends in `_folder` and holds a `str`, which is the same
        # assumption `folders` above encodes in its `dict[str, str]`.
        value: str = getattr(self, folder_field)
        return self.root / value

    @staticmethod
    def field_for(name: str) -> str:
        """Normalise a make-style variable name to a field name.

        Public because the spelling rule is not private to the layer readers below: the
        ``print`` command has to answer for ``SOURCE_FOLDER`` exactly as ``.rhiza/.env``
        does, and a second normaliser written against the same rule is a second thing to
        keep in step. A caller outside this module asking "which field is this?" is asking
        :class:`Config`, so it is spelled as a question :class:`Config` can be asked.

        The ``RHIZA_`` prefix is optional, so it is stripped -- but only when what remains
        is actually a field. Stripping unconditionally made ``RHIZA_CHECKS`` resolve to
        the unknown field ``checks``, so the setting was silently dropped and
        ``rhiza_checks`` was reachable from the environment only as ``RHIZA_RHIZA_CHECKS``.
        Trying the whole name as a fallback fixes that without disturbing the fields whose
        prefix *is* redundant: ``RHIZA_CI_OS_MATRIX`` still resolves to ``ci_os_matrix``,
        and the doubled spelling keeps working for anyone who found it.

        Args:
            name: e.g. ``RHIZA_CI_OS_MATRIX``, ``SOURCE_FOLDER`` or ``rhiza-checks``.

        Returns:
            e.g. ``ci_os_matrix``, ``source_folder``, ``rhiza_checks``.

        Examples:
            >>> Config.field_for("SOURCE_FOLDER"), Config.field_for("rhiza-checks")
            ('source_folder', 'rhiza_checks')
        """
        lowered = name.lower().replace("-", "_")
        stripped = lowered.removeprefix("rhiza_")
        if stripped in _FIELD_NAMES or lowered not in _FIELD_NAMES:
            return stripped
        return lowered

    @classmethod
    def load(cls, root: Path | None = None, **overrides: Any) -> Config:
        """Build a config by walking the six layers in order.

        Args:
            root: Repository root; defaults to the current directory.
            **overrides: Layer 5, the command-line flags. ``None`` values are ignored so
                an unset flag does not shadow a configured value.

        Returns:
            The resolved config.

        Examples:
            Layer 4 -- ``[tool.rhiza-task]`` in the manifest -- over the dataclass
            defaults, with an unset flag passed as ``None`` and correctly *not* shadowing
            what the manifest said:

            >>> import tempfile
            >>> from pathlib import Path
            >>> manifest = '''
            ... [tool.rhiza-task]
            ... source_folder = "lib"
            ... coverage_fail_under = 100
            ... uv_sync_args = "--group test"
            ... '''
            >>> with tempfile.TemporaryDirectory() as tmp:
            ...     root = Path(tmp)
            ...     _ = (root / "pyproject.toml").write_text(manifest)
            ...     cfg = Config.load(root, source_folder=None, typechecker="mypy")
            >>> cfg.source_folder, cfg.coverage_fail_under, cfg.typechecker
            ('lib', 100, 'mypy')

            A ``tuple[str, ...]`` field given as a string is split on whitespace rather
            than one character per argument, which is the make layer's own format and the
            bug ``__post_init__`` exists to prevent:

            >>> cfg.uv_sync_args
            ('--group', 'test')

            The manifest that carried the table is also what put the repository in a
            layer, and the check set follows from the layers rather than from a list
            anyone maintains:

            >>> cfg.layers
            ('python',)
            >>> cfg.rhiza_checks[-1]
            'pytest_rhiza.checks.test_docstrings'

            An unreadable setting fails here, before any tool is provisioned -- the shell
            ``case`` that used to validate it ran after:

            >>> with tempfile.TemporaryDirectory() as tmp:
            ...     Config.load(Path(tmp), typechecker="pyright")
            Traceback (most recent call last):
                ...
            ValueError: typechecker must be one of ty, mypy, both (got 'pyright')
        """
        root = (root or Path.cwd()).absolute()
        raw: dict[str, Any] = {}
        raw.update(_from_env_file(root / ".rhiza" / ".env"))
        raw.update(_from_rhiza_toml(root / "rhiza.toml"))
        # Cargo before pyproject, so a repo carrying both -- a Rust crate with a Python
        # binding package, say -- resolves to the same settings as the Python-only repo it
        # grew out of, rather than to whichever manifest happened to be read last.
        raw.update(_from_manifest(root / "Cargo.toml"))
        raw.update(_from_manifest(root / "pyproject.toml"))
        raw.update(_from_environ(os.environ))
        raw.update({k: v for k, v in overrides.items() if v is not None})

        # .python-version wins over a configured python_version for the reason python.mk
        # reads it: it is what uv itself honours, so a second source of truth could only
        # ever disagree.
        if pinned := _pinned_python(root / ".python-version"):
            raw["python_version"] = pinned

        known = {f.name for f in fields(cls)} - {"root"}
        return cls(root=root, **{k: v for k, v in raw.items() if k in known})


def _pinned_python(path: Path) -> str | None:
    """Return the version a ``.python-version`` file pins, read the way uv reads it.

    uv ignores blank lines and lines starting with ``#``, and takes the first of several
    versions as the one to use. The whole text used to be passed on instead, so either made
    ``uv venv`` fail on a file uv itself accepts (#361).

    Args:
        path: The file, which need not exist.

    Returns:
        The first version, or None when there is no file or it names none.
    """
    if not path.is_file():
        return None
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return next((line for line in lines if line and not line.startswith("#")), None)


def _overlap(target: Path, claimed: Mapping[str, Path]) -> str | None:
    """Return the label of the first claimed folder ``target`` equals, sits in, or contains.

    Containment is checked both ways, because both double-list a file: ``src/pkg`` under
    ``src`` does, and so does ``.`` over ``src``.

    Args:
        target: A resolved folder about to be measured.
        claimed: The folders already measured, by the label a message names them with.

    Returns:
        The clashing folder's label, or ``None`` when ``target`` overlaps none of them.
    """
    for label, folder in claimed.items():
        if target.is_relative_to(folder) or folder.is_relative_to(target):
            return label
    return None


_FIELD_NAMES = frozenset(f.name for f in fields(Config))
"""Every field name, for :meth:`Config.field_for`. Built once rather than per variable."""

_FIELD_TYPES = {f.name: str(f.type) for f in fields(Config)}
"""Each field's annotation, as the string ``from __future__ import annotations`` makes it."""

_TYPE_CHECKS: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "str": ("text", lambda v: isinstance(v, str)),
    # A bool is an int to `isinstance`, and `coverage_fail_under = true` is not a floor of 1.
    # A float is allowed because coverage accepts one: `99.5` is a floor somebody may have.
    "int": (
        "a number",
        lambda v: not isinstance(v, bool) and (isinstance(v, int) or (isinstance(v, float) and math.isfinite(v))),
    ),
    "bool": ("true or false", lambda v: isinstance(v, int) and v in (0, 1)),
    "tuple[str, ...]": ("a list of text", lambda v: isinstance(v, tuple) and all(isinstance(p, str) for p in v)),
}
"""What a message calls each type, and whether a value has it. ``root`` is a ``Path``, set by
the caller rather than by a settings file, and is checked by :meth:`Config._validate_root`."""


def _from_env_file(path: Path) -> dict[str, Any]:
    """Read ``.rhiza/.env``.

    An empty assignment (``RHIZA_CI_OS_MATRIX=``) is dropped rather than carried as an
    empty string, for the reason given in :func:`_from_environ`: that rule mirrors make's
    ``?=``, which is what ``rhiza_ci.yml`` relies on when it exports the matrix empty for
    every consumer so their own ``.rhiza/.env`` can answer.

    **A consequence, now that one default is non-empty.** The rule used to be justified as
    "no field's type has a meaningful empty value", and that stopped being true when
    :attr:`Config.mkdocs_extra_packages` gained a default: for it, empty means "install no
    plugins", which is a real choice rather than an absent one. It is expressible as
    ``mkdocs-extra-packages = []`` in a manifest, where TOML distinguishes an empty array
    from an absent key -- and *not* here or in the environment, where both arrive as the
    same empty string. The behaviour is unchanged and deliberate: the matrix case above
    needs it, and a dotenv layer cannot tell the two apart. Only the reasoning is amended,
    so a reader does not conclude from the old wording that ``[]`` is meaningless anywhere.

    Args:
        path: Path to the dotenv file.

    Returns:
        Parsed settings; empty when the file is absent.
    """
    if not path.is_file():
        return {}
    # `KEY` with no `=` parses as None; an empty string is dropped like any other.
    return _from_environ({k: v or "" for k, v in dotenv_values(path).items()})


def _from_manifest(path: Path) -> dict[str, Any]:
    """Read ``[tool.rhiza-task]`` from a language manifest.

    ``pyproject.toml`` and ``Cargo.toml`` alike: the table is namespaced under ``tool``,
    which cargo ignores as readily as any Python build backend does, so one reader serves
    both and a Rust crate needs no file a Python project does not have.

    Args:
        path: Path to pyproject.toml or Cargo.toml.

    Returns:
        Parsed settings; empty when the file or the table is absent.
    """
    return _table(path, lambda data: data.get("tool", {}).get("rhiza-task", {}))


def _from_rhiza_toml(path: Path) -> dict[str, Any]:
    """Read ``rhiza.toml``, the manifest-free settings file.

    Settings sit at the top level, because a file named after this tool has nothing to
    namespace against. A ``[tool.rhiza-task]`` table is honoured too, and wins when both
    are present: the pyproject spelling is what a reader will have seen first, and
    silently ignoring it would be the worst of the three possible behaviours.

    The ``tool`` table itself is left out of the top-level reading: it is a namespace, so
    another tool's table in this file is not a misspelled setting of ours.

    Args:
        path: Path to rhiza.toml.

    Returns:
        Parsed settings; empty when the file is absent.
    """
    return _table(
        path, lambda data: data.get("tool", {}).get("rhiza-task") or {k: v for k, v in data.items() if k != "tool"}
    )


def _table(path: Path, select: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Read a TOML file and normalise the selected table's keys and values.

    Values here are already typed by TOML, so they bypass :func:`_coerce` -- a TOML array
    arrives as a list and is tupled, nothing is parsed out of a string.

    A key that is not a setting is an error, because both tables belong to this tool and
    the only thing it can be is a mistake. It used to be dropped, so ``coverage_fail_undr =
    100`` left the floor at the shipped 90 on a green run (#287). The dotenv file and the
    environment stay lenient: both carry names that were never addressed to this package.
    ``root`` counts as unknown, since a file cannot say which repository it is in.

    Args:
        path: Path to the TOML file.
        select: Picks the settings table out of the parsed document.

    Returns:
        Parsed settings; empty when the file is absent or unreadable.

    Raises:
        ValueError: When the file is not valid TOML, or names a setting that does not
            exist. A settings file that does not parse is a mistake worth reporting, not a
            file to skip -- unlike an absent one.
    """
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        msg = f"{path.name} is not valid TOML: {exc}"
        raise ValueError(msg) from exc
    table = select(data)
    if not isinstance(table, dict):
        return {}
    unknown = [k for k in table if k.replace("-", "_") not in _FIELD_NAMES - {"root"}]
    if unknown:
        msg = f"unknown setting(s) in {path.name}: {', '.join(unknown)}"
        raise ValueError(msg)
    return {k.replace("-", "_"): tuple(v) if isinstance(v, list) else v for k, v in table.items()}


def _from_environ(environ: Mapping[str, str]) -> dict[str, Any]:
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

    Returns:
        Parsed settings.

    """
    settings = ((Config.field_for(k), v) for k, v in environ.items())
    return {k: _coerce(k, v) for k, v in settings if k in _FIELD_NAMES and v.strip()}


def _parse_number(value: str, decimal: bool) -> Any:
    """Read a number from a string setting, or return the string when it is not one.

    Args:
        value: The stripped string.
        decimal: Whether a decimal such as ``85.5`` is a number here. It is one for a numeric
            setting in TOML, and was refused in the environment until #419. ``nan`` and
            ``inf`` come back as floats, which :meth:`Config._validate_types` rejects.

    Returns:
        An ``int`` where the text is one, else a ``float`` when ``decimal``, else ``value``.
    """
    for parse in (int, float) if decimal else (int,):
        with contextlib.suppress(ValueError):
            return parse(value)
    return value


def _coerce(name: str, value: str) -> Any:
    """Turn a string setting into its field's type, as far as the string allows.

    Three shapes exist in ``.rhiza/.env`` today and all must keep parsing: a JSON array
    (``RHIZA_CI_OS_MATRIX=["ubuntu-latest","macos-latest"]``), a semicolon-separated list
    (``LICENSE_FAIL_ON=GPL;LGPL;AGPL``), and a plain scalar.

    Which shape applies is decided by the field, not guessed from the text. It used to be
    guessed, so ``DOCKER_IMAGE=2024`` arrived as an int (#296). A string that does not fit
    its field is returned as it is, for :meth:`Config._validate_types` to report.

    Args:
        name: The field the value is for.
        value: The raw string.

    Returns:
        A ``str``, ``int``, ``float``, ``bool`` or ``tuple[str, ...]``.

    Raises:
        ValueError: When a list setting opens with ``[`` and is not a JSON array.
    """
    value = value.strip()
    kind = _FIELD_TYPES[name]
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
