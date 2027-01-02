---
icon: material/tune
---

# Configuration

The make layer built its settings from three overlapping mechanisms: `?=` defaults in the
fragment that owned a setting, `+=` accumulation from other fragments, and a repo-owned
`Makefile` or `local.mk` assigning over the top. The precedence was a *consequence of
include order* — which is why `rhiza.mk` had to explain that `-include .rhiza/make.d/*.mk`
comes last and `-include local.mk` last of all.

Here the order is explicit and testable.

## Six layers

Lowest precedence first — each layer overrides the ones above it:

```mermaid
flowchart TD
    D["1 · dataclass defaults"] --> E["2 · .rhiza/.env<br/><small>developer-local</small>"]
    E --> T["3 · rhiza.toml<br/><small>language-neutral, committed</small>"]
    T --> M["4 · [tool.rhiza-task]<br/><small>Cargo.toml, then pyproject.toml</small>"]
    M --> V["5 · RHIZA_* env vars"]
    V --> F["6 · command-line flags"]
```

| # | layer | notes |
|---|---|---|
| 1 | dataclass defaults | the table [below](#settings) |
| 2 | `.rhiza/.env` | kept unchanged, because it is already the file consumers edit and the reusable workflows read it too |
| 3 | `rhiza.toml` | the language-neutral file — the only committed settings surface a Go module can have |
| 4 | `[tool.rhiza-task]` in the manifest | `Cargo.toml`, then `pyproject.toml` |
| 5 | `RHIZA_*`, or bare make-style variables | `RHIZA_COVERAGE_FAIL_UNDER=95` or `COVERAGE_FAIL_UNDER=95` |
| 6 | command-line flags | `--strict`, `--root` |

!!! note "`.rhiza/.env` is now developer-local"
    rhiza no longer ships `.rhiza/.gitignore`, whose entire content was the `!.env`
    negation that kept the file tracked. It therefore falls under the shipped
    `.gitignore`'s `.env` rule, and **a CI checkout never contains it**. Anything CI needs
    belongs in layer 3 or 4.

### Why two files, not one

Neither layer 3 nor layer 4 alone covers the three language layers: `pyproject.toml` is
Python-only, and a repository that already moved its settings there should not have to
move them again.

`rhiza.toml` ranks *below* the manifest deliberately, so that adding it to a Python
repository cannot silently outrank the table already there.

=== "pyproject.toml"

    ```toml
    [tool.rhiza-task]
    source_folder = "src"
    typechecker = "ty"
    coverage_fail_under = 95
    license_ignore_packages = ["docutils"]
    ```

=== "rhiza.toml"

    ```toml
    # A Go module or a Rust crate, or any repo that would rather not thread
    # settings through a manifest.
    source_folder = "cmd"
    coverage_fail_under = 95
    ```

=== "Cargo.toml"

    ```toml
    # Cargo ignores unknown top-level tables, so this is as harmless here as
    # it is in pyproject.
    [tool.rhiza-task]
    source_folder = "src"
    coverage_fail_under = 95
    ```

In `rhiza.toml`, settings sit at the top level; a `[tool.rhiza-task]` table is honoured too
and wins when both are present.

A name in either place that is not a setting is an error: `rhiza-task` reports the name and
the file, and exits 2. That catches a misspelled threshold, which would otherwise leave the
default in force on a green run. The environment and `.rhiza/.env` are not checked, because
both carry names that belong to other tools.

So is a file that is not saved as UTF-8, `.rhiza/.env` included, and a `tool.rhiza-task` that is
not a table, such as `rhiza-task = "strict"` under `[tool]`.

A *value* of the wrong type is an error in every layer, and the message names the setting. In
TOML that means quoting text and not quoting numbers: `python_version = "3.13"`, but
`coverage_fail_under = 95`. In the environment and `.rhiza/.env` everything is text, so the
setting decides how it is read.

## Reading a resolved value

`print` replaces make's `print-%` pattern rule, and collapses all six layers to the one
value a task will actually see:

```bash
uvx rhiza-task@1.22.0 print coverage_fail_under
uvx rhiza-task@1.22.0 print COVERAGE_FAIL_UNDER   # either spelling
```

Field names are the lowercased make variables, so the mapping to what a consumer already
knows stays one-to-one and greppable. `print` exits 2 when the setting does not exist.

## An empty value is unset

In the two string-valued layers, an empty value **leaves the layer below it alone** rather
than resolving to `""`:

```bash
RHIZA_CI_OS_MATRIX= uvx rhiza-task@1.22.0 ci-os-matrix   # still the default
```

That is make's `$(or ...)` rule, and the reusable workflows depend on it: `rhiza_ci.yml`
exports one for every caller and deliberately leaves it empty for consumers, whose own
`.rhiza/.env` is meant to answer.

## Settings

A `.python-version` file wins over `python_version`, wherever that is set. It is read as uv
reads it: comments are ignored, and the first version listed is the one used.

### Layout and versions

| setting | default | what |
|---|---|---|
| `source_folder` | `src` | the package tree the gates measure |
| `extra_source_folders` | `()` | more Python the Python gates measure alongside `source_folder`: `typecheck`, `security`, `deps`, `docs-coverage`, `complexity`, `semgrep`, the coverage floor and `rhiza-test`'s doctests. Each entry must be a directory inside the root holding `*.py`, and must not equal, contain or sit inside `source_folder` or another entry, or loading fails |
| `tests_folder` | `tests` | the test tree |
| `docs_folder` | `docs` | the prose docs tree: `docs-examples` checks its examples, and `book` adds the reports and notebooks to it |
| `marimo_folder` | `docs/notebooks` | Marimo notebooks, exported into the book |
| `book_output` | `_book` | where `book` expects the built site. The build itself writes to `site_dir` from `mkdocs.yml`, so set both to the same folder, or `book` fails. `book` deletes this folder before building, so it must be inside the root and must not overlap any other folder setting, or loading fails. `clean` removes it too, unless it holds files tracked by git |
| `python_version` | `3.13` | the interpreter tasks provision |

### Gates and thresholds

| setting | default | what |
|---|---|---|
| `coverage_fail_under` | `90` | the coverage floor. In Python `test` and `coverage` enforce it, in Rust and Go only `coverage` |
| `docs_coverage_fail_under` | `100` | the docstring floor `docs-coverage` hands interrogate |
| `complexity_max` | `15` | the ceiling `complexity` enforces: cyclomatic in Python (radon) and Go (gocyclo), cognitive in Rust (clippy) |
| `test_timeout` | `60` | the per-test timeout `test`, `coverage` and `test-lowest` pass as `--timeout`; `0` is off |
| `typechecker` | `ty` | `ty`, `mypy` or `both` |
| `ty_version` | `==0.0.78` | what `typecheck` provisions `ty` as, appended to the name |
| `mypy_version` | `==2.5.0` | the same for mypy; empty means newest |
| `bandit_version` | `==1.9.4` | what `security` provisions `bandit` as, appended to the name; empty means newest |
| `deptry_version` | `==0.25.1` | the same for `deps` |
| `interrogate_version` | `==1.7.0` | the same for `docs-coverage` |
| `pip_licenses_version` | `==5.5.5` | the same for `license`; 6.x refuses many Python patch releases |
| `radon_version` | `==6.0.1` | the same for the Python layer's `complexity` |
| `semgrep_version` | `==1.190.0` | the same for `semgrep` |
| `license_fail_on` | `("GPL", "LGPL", "AGPL")` | matched as **substrings** |
| `license_ignore_packages` | `()` | packages exempt from the copyleft scan |
| `deptry_ignore` | `()` | deptry rule codes to suppress |

### The template sync

| setting | default | what |
|---|---|---|
| `template_ref` | `""` | the ref `update` moves `.rhiza/template.yml` to; empty re-syncs at the pinned one |

Two environment variables belong to the same task and are deliberately *not* settings, for
the reason `RHIZA_UV_BIN` is not one — they say where a tool lives on this machine, which is
not a property of the repository:

- **`RHIZA_CLAUDE_DIR`** — an existing rhiza-claude clone to read the sync scripts from.
  Never written to.
- **`XDG_CACHE_HOME`** — where this package keeps its own clone when the above is unset.

!!! tip "Adopting `docs-coverage` on a codebase that already exists"
    The floor defaults to 100 and stays there, because a docstring is either present or it
    is not. A repository arriving at 89% has no way to reach it in one commit, though, and
    the two workarounds are both worse than saying so: writing docstrings for every nested
    helper in one sitting, or shadowing the recipe in `local.mk` — which CI never reads, so
    the gate then passes locally and fails on the runner.

    Set the floor to what you have and raise it as a ratchet:

    ```toml
    [tool.rhiza-task]
    docs_coverage_fail_under = 89
    ```

    Only the Python layer takes a number. Rust and Go express the same gate as
    `-D missing_docs` and revive's `exported` rule, which are pass/fail on one item rather
    than a percentage over a tree, so there is no threshold for them to read.

!!! warning "`ty` and `mypy` are both pinned"
    `typecheck` used to pass the bare name to `uv run --with`, so the gate ran whatever was
    newest at the moment it ran. For a 0.0.x checker that is not a detail: one consumer saw
    a single warning locally, where `--with ty` reused the `ty` their lock file supplied,
    and twenty-four errors on a runner that had none to reuse — same commit, different
    checker. mypy was left floating for a while, as a post-1.0 checker, until mypy 2.5.0
    turned `mypy --strict` red on three unchanged consumers the day their CI next ran.

    Both are settings because no single answer is right for everyone. Move a pin to adopt a
    newer checker deliberately:

    ```toml
    [tool.rhiza-task]
    ty_version = "==0.0.60"
    mypy_version = "==1.18.2"
    ```

    Set either **empty** to go back to whatever is newest. That is a manifest-only
    spelling, for the reason `pytest_rhiza` documents below: the environment layer drops an
    empty value as unset, and only TOML tells an empty string from an absent key.

!!! note "`typechecker = "both"` fails if either checker does"
    `ty` runs first, and a failure there stops the run before mypy. This differs from
    `python.mk`, where `both` masked `ty`'s exit status behind mypy's. A typo like
    `typechecker = "tpye"` now fails *before* any tool is provisioned, rather than after —
    the shell `case` that used to validate this is a `__post_init__` check.

### Rust and Go

| setting | default | what |
|---|---|---|
| `cargo_flags` | `()` | extra flags for every cargo command that compiles the crate, e.g. `--locked`, `--release` or `--all-features`. `dist-check` leaves out `--release`, which `cargo package` refuses, and `--workspace` and `--exclude`, because it selects the publishable crates itself. `--profile` is not usable here: nextest reads it as its own setting |
| `go_flags` | `()` | extra flags for the go commands that compile the module, e.g. `-tags=integration`: `go test`, `go vet`, `go build` and `go list ./...`. The other tools, such as golangci-lint and govulncheck, do not get them |
| `go_test_flags` | `("-race", "-shuffle=on")` | the Go idiom for a CI run — `-shuffle=on` catches tests that depend on declaration order |

### Book, paper and slides

| setting | default | what |
|---|---|---|
| `mkdocs_extra_packages` | `("mkdocstrings[python]",)` | provisioned into the zensical build |
| `zensical_version` | `==0.1.8` | the book builder |
| `book_strict` | `false` | fail `book` when zensical warns, as it does about a link to a page or heading that is gone |
| `book_nav_strict` | `false` | fail `book-nav` on a page that is missing from the menu, instead of warning |
| `paper_folder` | `docs/paper` | the LaTeX root |
| `presentation_file` | `PRESENTATION.md` | the Marp source, relative to the repository root; the slides are written beside it |
| `marp_package` | `@marp-team/marp-cli` | unpinned, as `npm install -g` was; set `@marp-team/marp-cli@4.2.3` to pin |

!!! info "Why `mkdocs_extra_packages` defaults to something"
    rhiza's `book` bundle ships `docs/mkdocs-base.yml` with `mkdocstrings` enabled
    unconditionally, and every consumer inherits it via `INHERIT`. With this empty, `book`
    invoked `uvx zensical build` with no `--with`, and zensical refused:

    ```text
    Error: mkdocstrings plugin is enabled, but mkdocstrings is not installed.
    ```

    So the bundle shipped a config that could not build with its own default. A repository
    that wants no plugins sets `mkdocs-extra-packages = []` in its manifest — TOML only,
    deliberately.

### Docker

| setting | default | what |
|---|---|---|
| `docker_folder` | `docker` | the folder holding the `Dockerfile`; the build context is the repository root |
| `docker_image` | *(empty)* | when unset, the repository folder's name, lowercased and with characters docker refuses replaced |

`docker.mk`'s `DOCKER_FOLDER` was a `:=` rather than a `?=` — not configurable at all.
Both are ordinary settings now, because there is no longer a cost to making one.
`docker_image` is empty rather than a computed default because `?= $(shell basename
$(CURDIR))` cannot be spelled as a dataclass default, and keeping it empty keeps
`rhiza-task print docker_image` honest about the setting being unset.

### Environment and CI

| setting | default | what |
|---|---|---|
| `uv_sync_args` | `("--all-extras", "--all-groups")` | what `install` passes to `uv sync`. `audit` checks the extras and groups it selects |
| `ci_os_matrix` | `("ubuntu-latest",)` | feeds `ci-os-matrix` |
| `deploy_pages` | `true` | whether rhiza's reusable book workflow publishes to GitHub Pages |
| `pytest_rhiza` | pinned to a tag | the `rhiza-test` provider — a gate that moves under you is not a gate |

**Empty means "omit `--with` entirely."** The pin is right for a consumer, and wrong for the
one case that wants the opposite: trying an unreleased check against a real subject, which
otherwise means publishing something first. Set it empty and `rhiza-test` and
`test-pyproject` pass no `--with` at all, so `uv run` answers from the project environment —
where an editable path source, say, actually tracks the working tree:

```toml
[tool.rhiza-task]
pytest-rhiza = ""
```

TOML only, for the same reason as `mkdocs-extra-packages = []` above: `RHIZA_PYTEST_RHIZA=`
reads as unset, and only TOML tells an empty string from an absent key.

**`deploy_pages` is read by a workflow, not by a task**, which `ci_os_matrix` above already
is. It exists because the choice had nowhere else to live. rhiza's reusable `rhiza_book.yml`
takes a `deploy-pages` input, so the only place to spell it was the caller — and for a rhiza
consumer the caller is the `github-book` bundle's workflow stub, which is template-owned: an
edit there survives review and merge and is then overwritten by the next sync. Set it here
instead and the stub stays managed:

```toml
[tool.rhiza-task]
deploy-pages = false
```

That is the artifact-only mode rhiza's book guide describes — the generic `book` artifact is
still uploaded, and a consumer-owned job deploys it wherever it likes.

`pytest-rhiza = "."` looks like the shorthand and is a trap. `uv run --with .` resolves to a
**cached built copy** that is not rebuilt on edit, so a broken check goes uncaught while the
gate looks like it ran against your tree — worse than the pin, which at least declares what
it is.

### Detected, not configured

| setting | default | what |
|---|---|---|
| `layers` | *(detected)* | from the manifests present |
| `rhiza_checks` | *(derived)* | follows from `layers` |
| `extra_rhiza_checks` | `()` | [opt-in checks](#opt-in-checks) to run besides those |
| `strict` | `false` | turns `Skip` into failure |
| `root` | *(cwd)* | the repository to operate on |

Both `layers` and `rhiza_checks` are empty by default and filled in afterwards, because
both depend on the repository rather than on a constant. **Setting either explicitly
switches detection off for that field** — which is exactly what a repository carrying two
manifests but wanting one gate set needs:

```toml
[tool.rhiza-task]
layers = ["rust"]
```

```bash
RHIZA_LAYERS=rust uvx rhiza-task@1.22.0 test
```

### Opt-in checks

pytest-rhiza has checks that no layer turns on, because not every project wants them:

| check | what it finds |
|---|---|
| `test_imports` | Python: a private name imported from another module, modules that import each other in a circle, and an import against the project's layers |
| `test_test_suite` | Python: a test that checks nothing, and one that is skipped or expected to fail |

`extra_rhiza_checks` adds them to the ones the project already runs:

```toml
[tool.rhiza-task]
extra-rhiza-checks = ["pytest_rhiza.checks.test_imports"]
```

Layers and exceptions go in `[tool.pytest-rhiza]`, which
[pytest-rhiza's README](https://github.com/jebel-quant/pytest-rhiza#readme) describes. Files that
the rhiza template owns are left out.

pytest-rhiza drops more checks in its next version, most of them because a standard tool does the job.
Take them, and their settings, out of `pyproject.toml` before moving to it:

| check | use instead |
|---|---|
| `test_workflows` | [arbitre](https://arbitre.jdx.dev) |
| `test_public_api` | `griffe check`, before a release: it compares the public names with the newest tag |
| `test_code_size` | ruff's `PLR0915`, which limits the statements of a function |
| `test_docs` | `book_nav_strict` for pages missing from the menu, `book_strict` for links in the docs, and [`links`](tasks.md#quality) for links in the README |
| `test_docstrings` | nothing to do: `rhiza-test` runs these examples itself |
| `test_readme`, `test_readme_validation` | nothing to do: `rhiza-test` checks the README itself |
| `test_release_tags` | nothing to do: rhiza's release workflow refuses a tag that no branch contains |
| `test_test_suite`, `test_cargo_toml`, `test_go_module` | no replacement |

To drop a check instead, list the ones to keep in `rhiza_checks`, which replaces the derived set.

## No `+=` successor, and none needed

The three accumulators — `DEPTRY_FOLDERS`, `LICENSE_IGNORE_PACKAGES`, `RHIZA_CHECKS` —
have no replacement mechanism. Each was a bundle contributing something it owned, which a
task body now *derives* by asking whether the contributing task is registered. See `deps`
and `license` in `tasks/python.py`.

## This repository's own settings

`rhiza-task` configures itself with the mechanism it sells — layer 4:

```toml
[tool.rhiza-task]
coverage_fail_under = 100
```

The floor is raised from the shipped default of 90 because 90 is the *tool's* answer for a
repository it knows nothing about. At 100 no module can go untested, which is what allows the
test files here to differ from one per module.
