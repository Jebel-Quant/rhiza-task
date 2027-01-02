# rhiza-task

[![PyPI](https://img.shields.io/pypi/v/rhiza-task.svg)](https://pypi.org/project/rhiza-task/)
[![Downloads](https://static.pepy.tech/personalized-badge/rhiza-task?period=total&units=international_system&left_color=grey&right_color=blue&left_text=downloads)](https://pepy.tech/project/rhiza-task)
[![Python](https://img.shields.io/pypi/pyversions/rhiza-task.svg)](https://pypi.org/project/rhiza-task/)
[![CI](https://github.com/Jebel-Quant/rhiza-task/actions/workflows/ci.yml/badge.svg)](https://github.com/Jebel-Quant/rhiza-task/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Docs](https://img.shields.io/badge/docs-jebel--quant.github.io-blue)](https://jebel-quant.github.io/rhiza-task/)

<!--
The downloads badge counts `uvx rhiza-task` runs, and that is the point of having it rather
than an aside: this package is invoked far more often than it is installed into a project, so
a counter that missed uv would report a small fraction of its use. It does not miss it --
`uv` is by a wide margin the dominant installer here, and pip is a rounding error. Check it
rather than believing this comment:

  curl -sS 'https://sql-clickhouse.clickhouse.com/?user=demo&default_format=TabSeparatedWithNames' \
    --data-binary "SELECT installer, sum(count) FROM pypi.pypi_downloads_per_day_by_version_by_installer_by_type \
                   WHERE project='rhiza-task' GROUP BY installer ORDER BY 2 DESC"

Two things about the choice of service. It is pepy rather than shields because shields has no
PyPI *total* endpoint -- `img.shields.io/pypi/dt/...` 404s, and only `dm`/`dw`/`dd` exist -- so
a total means one more third-party service than the badge row already depends on. And what
either service counts is *file downloads*, which for a CI-invoked CLI is closer to a count of
pipeline runs than of people; mirror traffic is excluded, but a re-run is not.
-->

**One set of developer tasks — `test`, `typecheck`, `coverage`, `security`, `all` and
the rest of the gates — for Python, Rust and Go projects**, shipped as a pinned CLI. Nothing to
install and nothing to copy into your repository: `uvx` provisions it per invocation, and
the version you pin is the version every machine runs.

```bash
uvx rhiza-task@1.22.0 test
```

📖 **[Documentation](https://jebel-quant.github.io/rhiza-task/)** — the task catalogue,
the six configuration layers, and how to add a task of your own.

Sibling to [`pytest-rhiza`](https://github.com/jebel-quant/pytest-rhiza), whose checks are now
here, in the `rhiza-test` task, or in a standard tool.

> **Coming from the rhiza make layer?** Task names are unchanged.
> [Migrating from make](https://jebel-quant.github.io/rhiza-task/migration/) has the three
> steps, and the fragment-relocation trap that silently drops targets.

## Quick start

```bash
uvx rhiza-task@1.22.0 list          # what is available in this repository
uvx rhiza-task@1.22.0 all           # every gate, as CI runs them
uvx rhiza-task@1.22.0 test --strict # fail rather than skip when a gate measures nothing
```

Python tooling is provisioned per call — `uv run --with pytest …`, `uvx bandit …` — so a
fresh Python clone needs uv 0.9.0 or newer and nothing else; the Rust and Go layers call the `cargo` or
`go` already on PATH. A repository that prefers `make test` can keep a
`Makefile` of its own that forwards each target to `uvx rhiza-task <task>`.

## Tasks

| section | tasks |
|---|---|
| Python | `install` `test` `test-lowest` `test-minimal` `coverage` `typecheck` `security` `audit` `deps` `license` `docs-coverage` `dist-check` `sbom` `all` |
| Rust | `install` `cargo-tools` `test` `coverage` `typecheck` `complexity` `security` `deps` `license` `docs-coverage` `dist-check` `sbom` `all` |
| Go | `install` `go-tools` `test` `coverage` `typecheck` `complexity` `security` `deps` `license` `docs-coverage` `dist-check` `sbom` `all` |
| Quality | `fmt` `semgrep` `rhiza-test` `release-state` `todos` `links` `complexity` `docs-examples` |
| Testing extras | `benchmark` `hypothesis-test` `stress` |
| Book | `book` `book-nav` `serve` `marimo` `marimo-validate` |
| Dev | `doctor` `clean` `setup` |
| Template | `update` |
| Release | `validate-publisher` `require-distributions` `validate-artifact-url` |
| GitHub Helpers | `view-prs` `view-issues` `failed-workflows` `workflow-status` `latest-release` `whoami` |
| Docker | `docker-build` `docker-run` `docker-clean` |
| Git LFS | `lfs-install` `lfs-pull` `lfs-track` `lfs-status` |
| Paper | `paper` `joss` `paper-clean` |
| Presentation | `presentation` `presentation-pdf` `presentation-serve` |

Every task ends in one of four outcomes — **ok**, **failed**, **skipped** or **blocked**. A
task is blocked, and does not run, when a task it needs has failed. A task skips when what
it measures is absent: no tests folder, no `Dockerfile`, no `docker` on the machine. Skipping
keeps one command usable across very different repositories; `--strict` turns every skip
into a failure, so CI can assert that a gate actually measured something.

## One set of names, three languages

`test` is pytest in a Python project, `cargo nextest` in a crate and `go test` in a
module. A CI workflow can call `typecheck` or `coverage` without knowing the language.

The layer is chosen by the **manifest present**: `pyproject.toml` → python, `Cargo.toml` →
rust, `go.mod` → go. A repository with two gets both, in that order, and
`layers = ["rust"]` pins one. Any layer stays addressable by prefix — `rhiza-task
rust:test` — and `rhiza-task list --all` shows the tasks of the layers you do not have.

`coverage` writes `_tests/coverage.xml` in Cobertura format in every layer, at that exact
path, so a badge or a CI upload reads one file regardless of language.

## Configuration

Six layers, lowest precedence first: built-in defaults → `.rhiza/.env` → `rhiza.toml` →
`[tool.rhiza-task]` in the language manifest (`Cargo.toml`, then `pyproject.toml`) →
`RHIZA_*` environment variables → command-line flags.

```toml
[tool.rhiza-task]
source_folder = "src"
typechecker = "ty"
coverage_fail_under = 95
license_ignore_packages = ["docutils"]
```

`rhiza.toml` is the language-neutral file — the committed settings surface for a Go module,
which has no manifest to hold a table. Settings sit at the top level:

```toml
# rhiza.toml — a Go module or a Rust crate, or any repo that would rather not
# thread settings through a manifest
source_folder = "cmd"
coverage_fail_under = 95
```

[Configuration](https://jebel-quant.github.io/rhiza-task/configuration/) lists every
setting with its default.

## Adding a task

Register a module under the `rhiza_task.tasks` entry-point group — the same mechanism the
built-ins use, so a project's own task is a first-class citizen rather than an override.

```pycon
>>> from rhiza_task.spec import Guard, task
>>> from rhiza_task.uv import uvx

>>> @task("audit", "run the in-house audit", section="Quality", needs=("install",), guards=(Guard("source_folder"),))
... def audit(cfg):
...     """Audit the source tree."""
...     uvx("my-auditor", cfg.source_folder, cwd=cfg.root)
```

The decorator has already done the registering, so the task is now reachable by the same
`lookup` the runner and the CLI use:

```pycon
>>> from rhiza_task.spec import lookup

>>> spec = lookup("audit")
>>> print(spec.key, "-", spec.help)
audit - run the in-house audit
>>> print(spec.needs, spec.guards[0].folder, spec.section)
('install',) source_folder Quality
```

Both blocks are doctested by `rhiza-task rhiza-test`, so a change to the decorator breaks a
build rather than quietly outdating this page.

## Documentation

| page | what is there |
|---|---|
| [Getting Started](https://jebel-quant.github.io/rhiza-task/getting_started/) | exit-code semantics, the `Makefile` shim, when `--strict` is the right setting |
| [Tasks](https://jebel-quant.github.io/rhiza-task/tasks/) | every task in all three layers, what each guards on, and why some sit outside `all` |
| [Configuration](https://jebel-quant.github.io/rhiza-task/configuration/) | all six layers, and every setting with its default |
| [Language Layers](https://jebel-quant.github.io/rhiza-task/layers/) | polyglot repos, `rust:test`, and the three contracts every layer must honour |
| [Adding a Task](https://jebel-quant.github.io/rhiza-task/adding_a_task/) | guards, outcomes, and which of the four provisioning forms to reach for |
| [Migrating from make](https://jebel-quant.github.io/rhiza-task/migration/) | for repositories on the rhiza make layer: the steps, the behaviour changes, why not a Taskfile |
| [FAQ](https://jebel-quant.github.io/rhiza-task/faq/) | the failure modes, and what each one actually means |
| [Design](https://jebel-quant.github.io/rhiza-task/design/) | the model behind the package, its modules, and where the evidence for it came from |
| [API Reference](https://jebel-quant.github.io/rhiza-task/api/) | the public modules, generated from their docstrings |
| [Paper](https://jebel-quant.github.io/rhiza-task/paper/paper.pdf) | the argument written up long-form |

## Development

```bash
uv sync --all-groups
uv run pytest              # the fast inner loop
uv run rhiza-task all      # every gate `all` names, as CI runs them
```

The full pre-push check is `all` plus the gates deliberately outside it that `ci.yml`'s
`gates` job names:

```bash
uv run rhiza-task all --strict
uv run rhiza-task coverage
uv run rhiza-task complexity
uv run rhiza-task docs-examples
uv run rhiza-task release-state --strict
uv run rhiza-task test-minimal --strict
```

No test in the suite runs uv or any other tool: each task test asserts the argument vector
that *would* have been executed.

Start with [`CONTRIBUTING.md`](CONTRIBUTING.md); read [`CLAUDE.md`](CLAUDE.md) before a
large change — it carries the invariants no gate enforces.
