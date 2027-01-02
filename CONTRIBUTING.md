# Contributing

Two facts first, because both contradict what a Python repository normally looks like and
both cost time to rediscover.

## There is no `Makefile`

Run the gates through the CLI this package ships:

```bash
uv run rhiza-task list          # the whole registry, with prerequisites
uv run rhiza-task all           # every gate, exactly as CI runs them
uv run rhiza-task <task>        # one gate
```

`make test` will tell you there is no such file, and tools that probe for `make` will report
every gate unavailable. That is this repository's shape, not a broken checkout: this package
*is* the replacement for the template's make layer, so a repo consuming the template would
run its gates through a published copy of this code rather than the working tree — which is
circular. [`CLAUDE.md`](CLAUDE.md) has the full argument under *This repository is not
rhiza-managed*.

`uv run rhiza-task all` is the same entry point `ci.yml`'s `gates` job uses, so a green run
locally means the same thing it means on CI.

Some gates sit deliberately **outside** `all`, so running it alone does not exercise them.
`ci.yml`'s `gates` job names each one, and the full pre-push check does the same:

```bash
uv run rhiza-task all --strict
uv run rhiza-task coverage
uv run rhiza-task complexity
uv run rhiza-task docs-examples
uv run rhiza-task release-state --strict
uv run rhiza-task test-minimal --strict
```

`rhiza-task book-nav` is outside `all` too, and runs only on the branch that publishes the
book.

## Getting set up

```bash
uv sync --all-extras --all-groups     # or: uv run rhiza-task install
uv run rhiza-task all
```

Nothing else is required. There is no `.rhiza/` directory to sync, no secrets, and no
private index — `ci.yml` uses none either.

## What the gates will hold you to

Most of it is enforced, so this is a short list of what to expect rather than a set of rules
to remember:

| Expectation | Enforced by |
|---|---|
| 100% line coverage | `rhiza-task test`, `coverage_fail_under = 100` |
| 100% docstring coverage over `src/` **and** `tests/`, with an `Args:` per parameter | `rhiza-task docs-coverage` |
| No block above cyclomatic complexity 15 | `rhiza-task complexity` |
| `ruff` clean, formatted; markdown, shell and workflows linted | `rhiza-task fmt` |
| `ty` **and** `mypy --strict` clean | `rhiza-task typecheck` |
| Every fenced example under `docs/` parses, and `pycon` examples match their output | `rhiza-task docs-examples` |
| Every task has a real run in `integration/cases.toml`, or an entry saying where else it runs or why it cannot | `tests/repo/test_integration_cases.py`, under `rhiza-task test` |
| The docs name real tasks, settings, defaults, modules and minimum versions | `tests/repo/test_docs_match_code.py`, under `rhiza-task test` |
| The limits above, the tool pins and the CI steps are not loosened by accident | `tests/repo/test_safeguards.py`, under `rhiza-task test` |
| A test fails when an operator on a changed line of `src/` is wrong | `.github/scripts/mutation_check.py`, in CI |
| Functions and modules stay short, the public names are the recorded ones, and names in comments and pages exist | `tests/repo/test_quality_review.py`, under `rhiza-task test` |
| No module holds 6 blocks of complexity 6 or more | `.github/scripts/accumulation_ceiling.py`, in CI |
| A wrong setting ends in one line that names it | `tests/core/test_broken_settings.py`, under `rhiza-task test` |
| Every CI job is on the list of required checks | `tests/repo/test_workflows.py`, and `weekly.yml` for the setting on GitHub |
| Every task ends in a message, not a traceback, when its tool is missing, cannot be started, fails or writes nonsense | `tests/tasks/test_every_task.py`, under `rhiza-task test` |
| Workflows pin actions to a commit, give every job a time limit, tolerate no failure and paste no outside text into a script | `arbitre`, under `rhiza-task fmt`, and `tests/repo/test_workflows.py` for no tolerated failure, even by exception |
| Every page is in the site's menu, and every link to a heading finds it | `rhiza-task rhiza-test` |

The coverage floor is load-bearing rather than decorative: it is what justifies the
test-layout opt-out in `pyproject.toml`, so **lowering it invalidates that opt-out**. The
two move together or neither moves.

A new test goes in the folder for what it is about: `tests/core/` for the modules directly below
`src/rhiza_task`, `tests/tasks/` for the task modules, `tests/scripts/` for the CI scripts, and
`tests/repo/` for this repository's own workflows, pages and limits.

## Invariants to know before you start

These are the ones a newcomer breaks first, which is why they are explained here as well as
checked.

**The import graph is strictly layered**:

```text
settings  →  config, spec  →  uv  →  tasks/*  →  runner  →  cli
```

A lower layer never imports an upper one, there are no cycles, `src/` has no function-local
(deferred) imports, and no underscore-prefixed name crosses a module boundary in `src/` or
`tests/`. `tests/repo/test_layering.py` checks all four in every `rhiza-task test` run, by reading
the syntax tree rather than matching text.

**No test runs `uv`, or any other tool.** Every test patches `rhiza_task.uv`'s entry points
through the `Recorder` fixture in `tests/conftest.py` and asserts on the argument vector that
*would* have run. That is the point of the package rather than a shortcut: the make recipes
expressed their contract as shell, and the vectors are that contract made assertable without
provisioning a toolchain. So a new task's test asserts *what it would run*.

If you find yourself wanting a real subprocess in a test, that is the signal that the logic
belongs in a task body instead — which is why `docs-examples` is a task and not a test.

Real runs live in `integration/` instead, a sibling of `tests/` that the unit suite never
collects. Each case there runs a real task through the CLI against a checked-in fixture. A
new task needs a `[[case]]` in `integration/cases.toml`, or an `[[exempt]]` entry with a
reason. Run one layer's cases locally with `uv run --group test pytest integration -m python`
(or `go`, or `rust`); a case whose toolchain you lack skips.

## House style

The comments in this repository are unusually dense, and that is the convention. The rule
they follow: **say why, especially when the code looks wrong.** A `--partial-match`
flag, a `# nosec`, a version pinned one patch above upstream — each
carries the bug it prevents or the decision it records. When you change such code, change the
comment with it; a stale comment is worse than none.

One placement rule that is easy to get wrong: a suppression comment's reason goes *above* the
line, never after the marker, because bandit reads everything following `# nosec` as a list
of test IDs.

## Sending a change

Branch, commit, open a PR against `main`. `ci.yml` runs on every pull request; `rhiza-task
all` locally is the fastest way to know in advance what it will say.

[`CLAUDE.md`](CLAUDE.md) is the deeper reference — it records the conventions held by
discipline rather than by a gate, and the reasoning behind the decisions above. It is written
for anyone changing this repository, human or agent.
