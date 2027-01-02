# CLAUDE.md

Notes for anyone — human or agent — changing this repository. It records the conventions
that are held by discipline rather than by a gate, because those are the ones a newcomer
breaks first. Everything a gate already enforces is left to the gate.

`README.md` says what this package *is*; `docs/` explains how it works. This file is only
about working *on* it.

## This repository is not rhiza-managed

There is no `.rhiza/` directory. Nothing here is synced from `jebel-quant/rhiza`, no file
is template-owned, and **every file is locally owned and locally editable** — including
`.github/workflows/`, `.pre-commit-config.yaml`, `ruff.toml` and `pytest.ini`, which in a
managed repo would belong upstream. No `uses:` in this repository points at
`jebel-quant/rhiza`; `grep -rn 'uses:.*jebel-quant/rhiza' .github/` is how you confirm it,
and it should stay empty.

That is deliberate, and it is not an oversight to correct. This package is the thing that
*replaces* the template's make layer: a repo that consumed the template would run its
gates through a published, pre-release copy of this code instead of the working tree, which
is circular. Two visible consequences, both intended:

- **There is no `Makefile`.** Run gates as `uv run rhiza-task <task>`; `uv run rhiza-task
  list` prints the registry. Tools that look for `make` will report every gate unavailable,
  which is a fact about this repo's shape, not a broken checkout.
- **`rhiza-task semgrep` skips**, because the rule file it needs is `.rhiza/semgrep.yml`.
  `weekly.yml` records why that job is not lifted from upstream.

`rhiza-test` and `test-pyproject` are *this repo's own* tasks running `pytest-rhiza`, and
are unrelated to the absent template. Do not read them as evidence of a sync.

### The `rhiza_` filename prefix is residue, not a sync

Three workflows still carry it — `rhiza_book.yml`, `rhiza_paper.yml` and
`rhiza_release.yml` — and exactly one of them, `rhiza_release.yml`, still opens with
upstream's *This file is part of the jebel-quant/rhiza repository* boilerplate;
`grep -rn 'This file is part of the jebel-quant/rhiza' .github/` returns that one line. The
other two open with a local *Adapted from* note naming what was changed and why, which is
the honest header for what they now are. Either way the prefix is the history of how they
arrived (a copy, once) rather than a claim about how they are maintained: each is a full
local file with real jobs, nothing reconciles them against upstream, and editing them is
the normal way to change them.

`rhiza_release.yml` is the one not to rename, and the reason is in its own header:
**PyPI Trusted Publishing validates the exact workflow file path.** The trusted publisher
registered for this project names that filename, so renaming the file breaks publishing at
the next tag — and no gate here can catch it, because every job is green until a release
actually runs. Renaming it means editing PyPI's publisher entry in the same change.

**`rhiza_codeql.yml` and `rhiza_scorecard.yml` used to be the exception** — thin stubs that
`uses:`-delegated to reusable workflows in `jebel-quant/rhiza`, pinned at v1.4.2. Both are
now removed, which is what makes the paragraph above unqualified. Two consequences worth
knowing:

- **CodeQL security analysis runs from GitHub's default setup, not from a workflow.**
  GitHub's dynamic *code-quality* scan also reports on pull requests, but that is a
  different product from the security analysis. Default setup was enabled in repository
  settings on 2026-08-21 and covers `actions`, `python`, `go` and `rust` (the last two for the
  fixtures under `integration/`), which restores the coverage
  with no workflow file and no upstream dependency — strictly better than either
  delegating to a stub or vendoring the workflow. So there is deliberately no `codeql.yml`
  to find, and its absence is not a gap to fill:
  `gh api repos/Jebel-Quant/rhiza-task/code-scanning/default-setup` reporting
  `"state":"configured"` is how you confirm the coverage exists. That endpoint may report
  `"languages":[]` straight after a settings change even while the analyses run; the
  run's own jobs are the authority.
- **The OSSF Scorecard badge and SARIF upload are gone with the scorecard workflow.**
  `rhiza_release.yml` still generates SBOMs and build attestations, and `CODEOWNERS` still
  requests review, though no ruleset requires one — but those are kept for consumers rather than for a scorer, and their
  comments now say so on their own terms. Nothing here is scored by Scorecard; a comment
  that implies otherwise is stale and should be rewritten, not left as a hint that a run
  exists somewhere.

A local `rhiza-task scorecard` task was considered as a replacement and rejected: Scorecard's
checks are forge-API queries about the *remote* repository, so a local task could not give a
pre-push signal the way `bandit` or `pytest` do — it would restate what the workflow already
reported, while costing a public task name on a released package.

### The one local composite action

`.github/actions/setup-tectonic/` is the first and only `uses: ./` in this repository, and it
exists for a reason worth stating rather than copying: **two workflows compile the same
document.** `rhiza_paper.yml` publishes the PDF as an artifact and on the `paper` branch,
`rhiza_book.yml` the copy inside the book, and a typesetting engine's output moves between
versions — so a version skew between them would show up as two different PDFs of one paper,
with nothing to catch it. The distribution this replaced had the same hazard in a worse form:
a four-package apt list in each file, kept in step by hand.

So the action is where the engine's version, URL and sha256 live, exactly once. Two things
follow. `apt-get install tectonic` is **not** the alternative — tectonic is packaged for
Debian but not for Ubuntu noble, which is what `ubuntu-latest` is, and a first attempt at
this failed exactly there. And the composite action needs its **own** `dependabot.yml`
entry, because `directory: /` covers `.github/workflows` and not actions nested below
`.github/actions`; without it the `actions/cache` SHA inside would be the only unwatched
action pin in the repository.

## The layering invariant

The import graph is strictly layered. `tests/repo/test_layering.py` enforces the
rules below in every `test` run:

```
settings  →  config, spec  →  uv  →  tasks/*  →  runner  →  cli
```

Four rules follow. All four currently hold, and each has been broken at least once:

1. **A lower layer never imports an upper one.** `settings.py` imports nothing internal at
   all, and `config.py` only `settings`; `spec.py`'s single reference to `Config` is a forward
   one, `TYPE_CHECKING`-guarded with a comment saying why.
2. **No import cycles.**
3. **No function-local (deferred) imports.** A module-level cycle crashes and gets fixed; a
   deferred one survives for years. There are none — keep it that way rather than reaching
   for one to break a cycle you have just introduced.
4. **No underscore-prefixed name crosses a module boundary.** `cli.py` importing
   `config._key` was the one violation; it is now `Config.field_for`, public because two
   callers need the same spelling rule. If a private helper turns out to be needed
   elsewhere, promote it and document why it is public — do not import it as-is.

Within `tasks/`, siblings may share: `python.py`, `rust.py` and `go.py` all import
`install_hooks` from `tasks/quality.py`, and `quality.py` imports `check` from
`tasks/fences.py`. That is one layer, not an inversion.

Four modules under `tasks/` register no task. `reports.py` holds the readers that take a count
back out of the reports the gates' tools write, shared by the three language layers.
`fences.py` holds the fenced-example checker that `docs-examples` runs, extracted when it had
grown to two thirds of `quality.py`. It is also the worked example of **rule 4 deciding a design**: keeping the
`@task` in `quality.py` while moving the helpers meant either exporting seven
underscore-prefixed names, which rule 4 forbids, or giving the module a single public entry
point that takes the gate's whole body. It has one, `check`, and the helpers stayed private.
Reach for the same shape rather than promoting a handful of privates the next time a task
body outgrows its module. `nav.py` is that shape again: `book-nav`'s check, moved out when
`book.py` reached the accumulation ceiling (#458). `archives.py` reads the sdists and wheels
`dist-check` builds, moved out of `dist.py` for the same reason, and its names were public
already.

`settings.py` is the same shape one layer down: the readers behind `Config.load`, moved out of
`config.py` when that reached the ceiling (#476). Its one entry point, `read`, is given what it
needs to know about `Config`, because importing it would be a cycle. It is internal, like the
modules under `tasks/`: a consumer reads a setting through `Config`.

All four are read off the syntax tree. Rules 1 to 3 were held by discipline until #443, with
a grep to run by hand, which matched text: it reported a docstring line that begins with the
word "from", and could not tell `spec.py`'s permitted `TYPE_CHECKING` guard from a violation.
A new top-level module has to be given its place in that file's `LAYERS`, or the test fails.

**Rules 3 and 4 do not carry over to `tests/` identically.** Worth stating, because `tests/`
has many deferred imports and nothing explains them:

- **Rule 3 (no deferred imports) does not apply to `tests/`, and should not.** A test that
  registers a task with `@task` wants that import *inside* the test, so the registry is
  mutated within the scope the `registered` fixture cleans up; hoisting it to module level
  would leak a task into every other test in the file. `test_cli.py` is most of the count and
  every occurrence is that pattern. The rule exists because a deferred import in `src/` hides
  a cycle for years — a test function has no cycle to hide.
- **Rule 4 (no private name crosses a module boundary) *does* carry over**, because its
  reason is about callers rather than layers. `tests/core/test_uv.py` importing `_task_modules`
  from `conftest.py` was the one violation, introduced by #118 and caught by running a grep
  for private relative imports over `tests/` rather than by any gate. It is now `task_modules`, public with a
  docstring saying why — the promotion the rule asks for. **The grep stopped being enough for
  `tests/`, and #224 is why.** It needs a leading dot, so it only matches *relative* imports,
  and a test reaches `src/` through an absolute one. `from rhiza_task.config import _coerce`
  sat in two test modules from the initial import onwards, and the grep could not see either.
  Rule 4 is now asserted by `tests/repo/test_layering.py`, which reads the AST of `src/` and
  `tests/` and accepts both spellings, so the check runs in every `test` run instead of
  waiting for someone to remember the grep. The two tests that imported `_coerce` now check
  it through `Config.load`, the public path that calls it.

## Tests assert argument vectors, and never run uv

**No test in this suite runs `uv`, or any other tool.** Every test patches all **five** of
`rhiza_task.uv`'s entry points — `uv`, `uvx`, `uv_run`, `tool`, `capture` — through the
`Recorder` fixture in `tests/conftest.py`, and asserts on the argument vector that *would*
have been executed.

Five, and it was four until #116. `capture` was left out of the fixture while the other four
were patched, so each test that needed it patched it by hand; all of them did, so nothing
ever leaked, but the guarantee this paragraph makes was four fifths true and failed *open* —
a forgotten patch ran `gh` for real rather than erroring. `tests/core/test_uv.py` now asserts that
no task module holds a real entry point once the fixture has run, so the sentence above is
checked by a test rather than by this file being kept up to date.

**"Or any other tool" was the half that was still prose, and #151 is what it cost.** `uv.py`
is not the only door: four modules import `subprocess` directly, because what they run is not
a uv form at all — `tasks/quality.py`'s `_git`, `tasks/doctor.py`'s version probe,
`tasks/fences.py`'s `bash -n`, `tasks/go.py`'s cobertura pipe. Those were patched per test, by
hand, in exactly the shape #116 had already diagnosed one level up — and the fix for `capture`
did not generalise, because the leak assertion it added is built from `rhiza_task.uv`'s five
names and so cannot see a module that never bound one.

`conftest`'s `no_real_subprocess` closes them, and two things about its shape are the reusable
part. It is **autouse**, so a test that asks for no fixture at all is still covered — needing
to request `recorder` was itself a way to forget. And it **refuses rather than records**:
there is no single vector shape across a git call, a `--version` probe, a `bash -n` and a pipe
holding `stdin`/`stdout`, so a recorder would have to hand back a plausible zero to a test that
never said what it expected, which is a pass invented by the fixture. An `AssertionError`
naming the vector cannot be read as green.

It found five on the first run: `TestQuality`'s `rhiza-test` group was calling real
`git tag --list`, and passing only because a tmp directory is not usually inside a git
repository — on a machine where it is, those tests read that repository's tags. **That is the
argument for a guard that fails closed over a convention that holds**, and the rule to carry
forward is narrower than "patch your subprocesses": a new direct `subprocess` user needs
nothing, but a module switching to `from subprocess import run` binds the function into its
own namespace and slips the guard in silence — which is why `test_uv.py` pins the import
*form* as well as the guard itself.

**#157 is the third instalment of the same mistake, and where it was finally derived.** The
guard's own scope was written down by hand — `("run", "call")`, accurate for what `src/`
called that week — which is #116's tuple of twelve module names wearing a different hat.
`SUBPROCESS_ENTRY_POINTS` now comes from `subprocess.__all__`, minus three *properties*
rather than three names: the ints (`PIPE`, `DEVNULL`, `STDOUT`), the exception types, and
`CompletedProcess`, which the tests construct themselves. What is left starts a process, and
a starter this package begins using is covered before anyone notices they had to.

`os` is the door that stays open, because it cannot be closed the same way: every module uses
it for paths, so stubbing its attributes would break the suite rather than protect it. So the
guarantee is asserted from the other side — `test_uv.py` walks `src/`'s **AST** (not a grep;
a docstring naming `os.system` is not a call) and fails on anything that looks like a way to
start one. **bandit does not already cover this**, which is the assumption worth checking
rather than repeating: `B605` reports a literal `os.system` at LOW severity and `security`
runs `bandit -ll`, so a planted one passes that gate today. Verified by planting one.

**#162 is the fourth instalment, and it landed inside the fix for the third** — worth stating
because the pattern is now the most reliable thing to look for in this suite. That `os` check
began as a frozenset of 22 names, and it was missing `os.startfile` on the day it was written.
The #157 argument for it — *a list of the stdlib's API cannot drift when this package changes*
— was true, and answered only one of the two ways a list fails. **The other is being wrong at
the start, which not-drifting does nothing about.**

So the check matches a *shape*: the names `system`/`popen`/`startfile`/`fork`/`forkpty`, plus
anything beginning `exec`, `spawn` or `create_subprocess`. That cannot be short a member, and
it picked up two doors the list never considered — `asyncio.create_subprocess_exec`, and
`from os import system` followed by a bare call, which an attribute-only scan cannot see at
all. **Deriving from `dir(os)` is the trap to avoid**: `startfile` exists only on Windows, so
a runtime-derived set is complete on one platform and silently short on the others. The scan
is over-broad by design — a `.execute()` would trip it — and the answer when that happens is
`PROCESS_START_ALLOWED` with a reason, never a narrower pattern.

This is the point of the package rather than a shortcut: the make recipes expressed their
contract as shell, and the vectors are that contract made assertable without provisioning a
toolchain. So a new task's test asserts *what it would run*, not that running it works.

If you find yourself wanting a real subprocess in a test, that is a signal the logic under
test belongs in a task body rather than in the plumbing.

### The gates' own scopes start at `src/`, and Python elsewhere has to be added

`typecheck` runs `ty`/`mypy --strict`, `security` runs bandit, and the coverage floor measures
`--cov` — all over `source_folder`, which is `src`. That is right for a package whose product
is `src/`, and it means **Python added anywhere else is checked by ruff alone**, which lints
and formats but does not typecheck.

#156 put a real script under `.github/scripts/`, and #161 measured the hole by planting
`def broken(x: int) -> str: return x` in it: `typecheck`, `security` and `docs-coverage` all
reported `ok`. Only ruff objected, and only to the missing docstring. The script enforcing a
complexity gate was the least-checked Python in the repository.

Two things close it, and the split is worth copying rather than the specifics.
`pyproject.toml` lists `.github/scripts` in `extra-source-folders`, which closes the
**class** — a second script inherits every Python gate instead of the hole — and
`tests/scripts/test_ci_scripts.py` closes the **logic**, loading the script by path (that directory
is not a package and must not become one) and asserting the off-by-one at the ceiling
boundary that a manual run against a comfortably-passing repository could never have
distinguished. Loading it is also what holds the script at the coverage floor, now that the
floor measures it.

**#275 is why it is the setting and not a CI step.** Until then `ci.yml` ran
`uvx mypy --strict .github/scripts`, on the argument that widening `rhiza-task typecheck`
would tighten a shipped gate for every consumer. `extra-source-folders` (#272) retired that
argument — it is a per-repository opt-in, so listing a folder here changes nothing anyone
else runs — and the step was checking one gate where the setting brings every Python gate. A package that
ships the fix for "Python outside the package is checked by ruff alone" should be its own
first consumer.

The exception is the doctests: `Config.load`, `Config.field_for`, `Run.exit_code`,
`lookup` and `Guard.check` carry executable examples that do run. `tests/core/test_doctests.py`
is what runs them — `doctest.testmod` over every module `pkgutil` finds under
`src/rhiza_task`, one parametrised case each, plus five cases asserting those particular
docstrings still carry examples at all.

`rhiza-test` runs them too: pytest-rhiza's `test_docstrings` calls `doctest.testmod` on
every module under `RHIZA_DOCTEST_FOLDERS`, which the `rhiza-test` task sets to
`source_folder` (see `tasks/quality.py`). An earlier version of this file said that check
only asked whether a docstring exists; that was wrong, and `interrogate` is the
presence-only gate. `tests/core/test_doctests.py` is still worth keeping alongside it. It
reports one parametrised case per module rather than one aggregate test, it asserts that
the five load-bearing docstrings still *carry* examples (a module with none passes
`testmod` vacuously), and it runs under plain `pytest`, so the examples are gated in the
inner loop without the `rhiza-test` overlay.

Two things about the shape of that file, both deliberate. It imports every module under
`src/`, which is the one place the suite's hermeticism bends — harmless, because importing
a task module only registers its tasks, but it is why the rule above is about what a test
*runs* rather than what it imports. And the doctests are collected by a test rather than by
`--doctest-modules`: in the `test` task's vector that flag would ship to consumer repos,
where gating doctests is their call, and in `pytest.ini`'s `addopts` it would also apply to
`rhiza-test`'s `pytest --pyargs pytest_rhiza.checks.*` — gating a dependency's doctests in
this repo's name.

### The prose examples are gated too, and by a task rather than a test

The same argument applied twice over to `docs/`. `README.md`'s fences are covered by
pytest-rhiza's `test_readme_validation` under `rhiza-test`; the docs tree, whose
largest share of fences is in `getting_started.md`, was covered by
markdownlint asking whether the
*markdown* parses, and by nothing asking whether the commands did. `rhiza-task docs-examples`
is that gate, named by `ci.yml`'s `gates` job because, like `complexity`, it is deliberately
not an `all` prerequisite.

**The two gates divide by language, not by file**, and that is a correction to how this
worked. The rule they protect is unchanged — two gates reporting one verdict would make a
single fact read as two — but dividing by *file* left a hole: `README.md` was pytest-rhiza's
entirely, and its `test_readme_validation` never looks at `toml` or `yaml`, so the README's
two `[tool.rhiza-task]` examples were checked by **nothing**. Confirm it for yourself —
that module's source contains no reference to either language.

So pytest-rhiza owns README's **code** fences (`pycon`, `python`, `bash`) and `docs-examples` owns
**data** fences (`toml`, `yaml`) everywhere, README included. Nothing is checked twice, and
`DATA_FENCE_LANGUAGES` in `tasks/fences.py` is the one place to narrow if pytest-rhiza ever
learns toml. A broken python fence in the README still fails `rhiza-test`; a broken toml one
now fails `docs-examples`, which reports it on its own line so that the README's
data fences are never mistaken for the whole file.

It is a **task and not a test**, and that placement is the rule in this repo rather than a
preference: checking a shell fence means running `bash -n`, and no test here runs a tool. So
the logic belongs in a task body, exactly as the note above about wanting a real subprocess
in a test says. Its own tests then patch `bash` and `uv_run` and assert the vectors, like
every other task's. The pycon tests bend that one step and no further: their `uv_run`
stand-in runs the generated doctest driver in-process with `runpy`, which starts no process
but does exercise the real line arithmetic and `ELLIPSIS` flag, where a canned report would
test neither.

Two things a change to `docs/` should know. **A runnable example is a ```` ```pycon ````
fence** — a doctest transcript, `>>>`/`...` prompts with the expected output inline — the
convention across the fleet, and the one pytest-rhiza doctests in `README.md`. Every
pycon fence in one file is joined, in document order, into **one** doctest with a shared
namespace and `ELLIPSIS`, so `adding_a_task.md`'s pair works as written: the first fence's
`@task` is in scope for the second's `lookup`. A stale output fails the build at the line of
the example that printed it, and a fence flagged `+RHIZA_SKIP` in its info string is left
out and counted under `pycon +RHIZA_SKIP` on the unchecked line. The older
```` ```result ```` block — the expected stdout of every `python` fence above it — is
**retired**: it is no longer executed or diffed, and appears as `N result` on the unchecked
line, so a tree that still carries one sees it named rather than silently passed. It went
in #196 because `pycon` had taken `fences.py` to the accumulation ceiling, and every
decomposition needed `Fence` on both sides of the cut.

There are **two** pycon examples in the tree — that pair, and `layers.md`'s shadowing
example, whose answers used to sit in trailing `# 'python:test'` comments — and between them
that is **every example in the tree which produces output**. The `python` fences left define
a task, bind a name or quote a `Guard` fragment, and print nothing, so they are only
compiled. That invariant is the thing to preserve, and it is checkable rather than
remembered: the fences which print are exactly the fences which are doctested. A python
fence that starts printing should become pycon — a `result` block would no longer be
checked.

Count them with `grep -rcE '^\s*```(pycon|python|py)\s*$' docs/*.md`, and note the leading
`\s*` — some fences are **indented** inside a tabbed admonition (two in `adding_a_task.md`'s
Guards tabs), so a grep anchored at the line start misses them in silence. The `N pycon` and
`N python` on the gate's own summary line are the figures to reconcile against.
And fences in a language it cannot check (`mermaid`,
`makefile`, and those carrying no language) are **reported with a count** rather
than passed over in silence, because a green line with no numbers reads as full coverage.

`toml` and `yaml` used to be in that uncheckable list and are now parsed, which is worth
knowing for two reasons beyond the drop in the uncheckable count. The `toml` half is
in-process `tomllib` — stdlib at this package's Python floor, so it is checked on every
machine that can run the gate — and it covers every fence quoting this repo's *own*
`[tool.rhiza-task]` and `[tool.bumpversion]` settings, which is the class that goes stale
when a setting is renamed. The `yaml` half is a **provisioned subprocess**
(`uv run --no-project --with pyyaml`), deliberately not a dependency: `rhiza-task` is a
published CLI, so a runtime dependency is an install cost every consumer pays on every
`uvx` invocation, and two fences do not justify one. That makes yaml the second check
after `bash -n` that can go *unavailable* on a working machine, and both follow the same
rule — the fences are counted out of `checked` and named on their own `[INFO]` line, never
assumed sound. Parsing is not validation: a fence that parses may still name a setting
this package does not have, and for the workflow snippets arbitre already owns that
question over the real files.

### What a page or a workflow claims is compared with the code

Two test modules hold what repeated quality reviews kept finding by reading (#443), so that
the next drift is a failing test rather than a finding:

- `tests/repo/test_docs_match_code.py`: every task a page tells someone to run exists, every task
  is on `docs/tasks.md`, every setting is on `docs/configuration.md` with its real default,
  every settings example loads, every registered module is on `docs/api.md`, and every link to
  a heading finds it. Wherever a dependency's minimum or the number of outcomes is quoted, in
  `src/`, the workflows and this file too, it is the real one. **Raising a pinned tool version therefore means editing its row too.**
- `tests/repo/test_workflows.py`: a read-only default token, no `continue-on-error` and no
  `rhiza-allow` comment. The general rules are pytest-rhiza's `test_workflows`, which
  `rhiza-test` runs: a time limit on every job, every third-party action pinned to a commit, and
  no tag name, branch name or event text inside a `run:` script, where it would be executed. Pass
  such text through `env:`. **A new CI job goes in `.github/required-checks.txt`**, which this compares
  with `ci.yml`, and in the `main` ruleset, which `weekly.yml` compares with that file.

The rest came from asking what could get worse without a build failing (#445):

- `tests/repo/test_safeguards.py`: the limits, ruff families, tool pins, CI steps and release order
  are as strict as they were. A gate stays green when its own setting is loosened, so
  **loosening one means changing the expected value here in the same commit, and saying why.**
- `tests/tasks/test_every_task.py`: every registered task ends in a message, never a traceback, when
  its tool is missing, cannot be started, fails, or succeeds and writes nothing or nonsense, and a gate that counts
  from a report does not end `ok` when that report is nonsense. A new task gets all of it without
  being added. It is the one test file that runs the real `uv.py`, over a stand-in for
  `subprocess`, and it also fails for a tool that is provisioned without a version.
- `tests/core/test_broken_settings.py`: a wrong value for any setting, or a broken settings file, ends
  in one line naming it. It reads the settings off `Config`, so a new one is covered too.
- `integration/test_cases.py` fails when a task leaves a file that git does not ignore and the
  case does not list under `leaves`, and runs the cases marked `repeat` twice.

And `tests/repo/test_quality_review.py` holds what `/rhiza:quality` otherwise finds by reading: the
length of functions and modules, a program start that does not handle a refusal, a file or name
in prose that is gone, a test switched off, and the public API. A page missing from the menu is
pytest-rhiza's `test_docs`, under `rhiza-test`.
**`tests/repo/public_api.txt` records that API.** A line that has to go is a breaking change, and a new
line is a promise.

They check names and values, not sentences. A paragraph that explains something wrongly still
needs a reader. In `docs/paper/paper.tex` only the table of limits is compared, by
`tests/repo/test_safeguards.py`, which is why the paper quotes settings and no measured counts.

## The coverage floor is 100, and it is load-bearing

`[tool.rhiza-task] coverage_fail_under = 100` in `pyproject.toml`. `rhiza-task test` and
`rhiza-task coverage` both fail below it.

It is not a vanity number — **it is what justifies the test-layout opt-out.** The
folders follow `src/`, and most files one module of it, but not all: `test_layers.py`,
`test_bundles.py` and `test_every_task.py` cover what several task modules share, and
`tests/repo/` covers no module at all. `[tool.check_test_layout] enforce = false` declares that, and its
required `reason` argues that per-module coverage is guaranteed by the floor instead.

**So lowering the floor invalidates the opt-out.** The two move together, or neither moves.

The folders say what a test is about: `tests/core/` the modules directly below
`src/rhiza_task`, `tests/tasks/` its `tasks/`, `tests/scripts/` the scripts in
`.github/scripts`, and `tests/repo/` this repository, such as its workflows, pages and limits.
Only `conftest.py` and `test_rhiza_imports.py` are at the top; the latter cannot move, because
`test-minimal` looks for it at that path.

Every `# pragma: no cover` is structural and carries its reason on the line: a
`TYPE_CHECKING` guard, or an `if __name__ == "__main__"` delegation. Neither is reachable
under test by construction, so there is no exclusion left that a test could retire — a new
`# pragma: no cover` should be argued for rather than added. List the live ones with
`grep -rn 'pragma: no cover' src .github/scripts`; they are not counted here, because the
count this paragraph used to give was wrong (#291).

## Where the gates run

`ci.yml`'s jobs are the ones below, and its comments explain each in detail. The count is
deliberately not written here: the list *is* the enumeration, so a reader can count it, and
an integer in this sentence would be one more measured figure with nothing reading it back
(see the rule further down). In short:

- **`test`** — a 15-cell `pytest` matrix (3 OS × Python 3.11–3.15). **Windows is
  deliberate**, as the assertion that the shell dependency is gone, and the job carries a
  CLI smoke step because the suite stubs every subprocess and so never starts the CLI.
- **`lint`** — `ruff check` and `ruff format --check`, both halves always running.
- **`gates`** — the dogfood `uv run rhiza-task all --strict`, plus the gates deliberately outside
  `all`: `coverage`, `complexity`, `docs-examples` and `test-pyproject`. The last is outside it
  for a different reason than the others — `rhiza-test` already runs pytest-rhiza's pyproject
  checks, so this is the same assertions at higher verbosity — and looking redundant is how
  it came to run nowhere at all until #152. Its `--pyargs` selection is its own, and nothing
  else would notice it breaking. `test-minimal` runs there too, under `--strict`, as the
  only step that imports `src/` without the `test` group installed (#268).
- **`links`** — `rhiza-task links --strict`, which is lychee with `--offline` over
  `README.md`, `CONTRIBUTING.md` and `docs/`, so only *local* targets are resolved. The job
  installs a pinned lychee tarball and runs the task (#246), so CI and a pre-push run are
  one command; `--strict` turns the task's no-lychee skip into a failure. The network half
  stays in `weekly.yml`: an external 404 is somebody else's deploy, and a gate that fails for
  reasons its author cannot fix is one people learn to ignore. It is also the only thing checking docs cross-links at all — `docs-examples`
  asks whether fences parse, markdownlint whether the markdown is well-formed, and neither
  follows a link.
- **`mutation`** — on a pull request, `.github/scripts/mutation_check.py` changes one operator
  at a time on the lines of `src/` it touches, and fails when the unit suite stays green
  (#445); `weekly.yml` tries all of `src/`. The coverage floor cannot ask this: it counts a
  line whose result nothing asserts. **The answer to a finding is a test.** Only a change that
  makes no difference anyone could observe goes in `mutation_accepted.toml`, with its reason;
  entries are keyed by function and expression, and one that no longer applies fails. Run it
  by hand in a sandbox, because a changed program runs with your rights.
- **`python-layer`**, **`go-layer`** and **`rust-layer`** — the three layers' vectors against
  a *real* toolchain. Since #253 each is one step, `pytest integration -m <layer>
  --require-tools`, running the cases in `integration/cases.toml`; see *The integration
  suite* below for how that works. **`python-layer` runs on
  Windows and macOS as well as Linux; the others do not, and that is a decision rather than
  an omission** — see #158 and #254, and the comment on the job. The precedent is #148: a vector that was
  well-formed, unit-asserted and unrunnable on Windows shipped in a release, and a consumer's
  red matrix caught it rather than anything here. Layer jobs exist to catch exactly that, so
  all of them looking at one platform meant the class of bug was guarded on Linux only.
  `python-layer` is the cheapest place to fix that and the most exposed — no docker, no `gh`,
  no cargo, no go, just uv and a scratch project, and `test` and `coverage` are the vectors
  that touch paths hardest. The rest stay Linux-only: docker and git-lfs on a Windows runner
  are more runner than vector, and cargo and go would each need a toolchain install per cell.

  These exist because those layers' coverage is entirely argument-vector assertions, so a vector that is
  well-formed and *wrong* passes every other gate here and breaks in the first consumer that
  runs it. The Python one was added last and is the least obvious: `gates` already runs
  `rhiza-task all`, but against *this* repository — the package's own tree, with a manifest
  tuned to it — so the shipped defaults a consumer actually gets were the part going
  unexercised.
- **`minimum-uv`** — `python-layer`'s cases again, on Linux, with the oldest uv `doctor` accepts
  (#487). Every other job runs a current uv, so nothing noticed that `doctor` approved versions
  on which `install` could not run. `tests/repo/test_safeguards.py` holds the job, `doctor` and the
  docs to one version.
- **`bundle-layer`** — the same argument carried past the language layers, which is where it
  always led: `docker`, `presentation`, `marimo`, `lfs` and the GitHub helpers had no real
  execution anywhere, so around eighteen shipped vectors rested on unit assertions alone.
  One job rather than five, because docker, node, git-lfs and `gh` are all preinstalled on
  `ubuntu-latest` and the language layers are separate only because each needs its own
  toolchain. `joss` (#147) runs here too, because it is a docker vector: it pulls the inara
  image at the tag `JOSS_IMAGE` pins, so a bump of that hand-reviewed pin is typeset for real
  on its own pull request. **Four vectors are deliberately absent and cannot be added**: `docker-run`
  (`-it`), `presentation-serve`, `marimo` and `serve` each block forever by design, so a
  step running one would hang to the timeout rather than report. `presentation-pdf` is
  absent for a weaker reason — Marp renders PDF through headless Chrome, so it would
  download a browser per run, and its vector differs from `presentation`'s by one flag the
  suite already asserts. `lfs-pull` needs a remote holding LFS objects, and the fixture has
  no remote.

  **`clean` runs here too, and it is the one with a fixture rather than a flag.** It ran
  nowhere until #152, although it *deletes* files and branches: `git clean -d -X -f` plus
  an rmtree plus `git branch -D`, covered by unit tests that patch `subprocess.run` and so
  cannot ask whether real git agrees a branch is gone. The fixture is a real repository with
  a real remote, and the branch is made gone the way it goes gone in life: pushed, then
  deleted upstream. Its four assertions separate the halves that a zero exit cannot —
  and the ignored file it looks for is `scratch.log` rather than `dist/` on purpose, because
  `dist` is in `CLEAN_ARTIFACTS` and the rmtree would remove it whether `git clean` ran or
  not.
- **`extras-layer`** — the same argument again, and the family it had stopped short of. The
  Testing extras bundle was the last set with no real execution: `benchmark`, `stress` and
  `hypothesis-test` ran **nowhere**. It is the sharpest case rather than the mildest, because
  `benchmark` pins `pytest-benchmark` and `pygal` exactly, because benchmark numbers only
  compare within a tool version, and those pins exist in one place, the vector itself, with
  nothing else installing them.
  `grep -n withs= src/rhiza_task/tasks/extras.py` is where to read them; they are not copied
  here, for the reason the rule below gives. A separate job rather than three cases on
  `python-layer`'s fixture, which is minimal because anything more would be testing the
  fixture: these three need a benchmarks folder, a stress folder, marker registrations and a
  property test. Unlike `bundle-layer`, this job leaves no vector out — every task in the
  section runs here.
- **`lowest-deps`** — resolves `--resolution lowest-direct` to prove the manifest's floors
  are real, and since #169 it does that by calling `rhiza-task test-lowest` rather than uv
  directly. It was the last job here restating how the suite runs, and calling uv is exactly
  what kept it outside `setup` — which is the whole argument for the task existing, since a
  consumer whose `local-setup.sh` provisions a native binary got a red floors job diagnosing
  a missing binary as a resolution failure. `python-layer` runs the same task against its
  scratch project, and the two are not redundant: there the floors read back are the ones
  `PYTEST_WITHS` injects, since that fixture declares only pytest and pytest-cov and leaves
  xdist, html, mock and timeout entirely to the injection. Its bare `pytest` is also what
  failed the job on the first run — **a requirement with no lower bound is not a floor**, and
  `lowest-direct` resolves it to the oldest release on PyPI. That is not the task being
  stricter than the job it replaced: plain `uv sync --all-extras --all-groups --resolution
  lowest-direct` fails identically, which is checked rather than assumed.
- **`template-layer`** — `update` against the template's *real* sync scripts, on a throwaway
  managed repository with a real pointer file. It is the one task with no fixture-free way to
  be exercised, and the one whose unit tests can say least for it: `update` drives *another
  repository's* scripts, so the suite asserts the vector this package sends and nothing about
  whether `sync.py` still accepts it — exactly the gap #148 shipped a release through. The
  ref it syncs to is deliberately an old one, because being behind the latest release is the
  case a consumer is in. Read a failure as "the front door and the scripts disagree", which
  is actionable here even when the change was upstream — the other side of the line `links`
  draws for its network half.

One addition to an existing job is easy to miss when counting:
`rhiza_paper.yml` runs **`paper-clean`** as its last step, because that is the only job in
the repository with a compiled paper to clean, and it is #152. The
`paper-clean` step is last for a reason worth knowing before moving it: `paper_clean` removes
the **PDF as well as** the aux files, so the upload and the `paper`-branch push must already
have finished with it. Its assertions name `.pdf` and `.log`, which is what tectonic actually
leaves — looking for a `.aux` would pass against a `paper-clean` that deleted nothing.

Two things follow for a change to `pyproject.toml`:

- **A declared floor is tested, so it is a claim.** Raising one needs a reason, and so does
  keeping one that no longer works: #437 raised typer's because help crashed at it.
- **A new test-group dependency needs a floor that works at the floor.** `lowest-deps`
  installs the oldest version every range allows, together — so a dependency whose floor
  predates the resolved `pytest 8.0.0` will fail there and nowhere else.

`ruff` is pinned to the same version in `ci.yml` and `.pre-commit-config.yaml`, on purpose,
and dependabot moves neither. So is `arbitre`, in `weekly.yml` and the hooks; it checks the
workflows, with its rules and the accepted findings in `.github/arbitre.yaml`. `.github/dependabot.yml` records at its foot which pins are
manual and why.

### The integration suite, and which tasks get a real run

`integration/` is the one place in this repository where tests start processes on purpose,
and it is a **sibling of `tests/`, not a folder inside it**. `tests/conftest.py`'s autouse
`no_real_subprocess` would apply to anything below it, and `pytest.ini`'s
`testpaths = tests` keeps `rhiza-task test` and a bare `pytest` from collecting it. So the
rule above that no test runs a tool still holds for the unit suite without an exception.

`integration/cases.toml` is a table of cases. Each case names a task, a fixture under
`integration/fixtures/<layer>/`, an optional overlay (a broken variant that differs by a file
or two), the expected status, and the output lines and files that must appear.
`integration/test_cases.py` copies the fixture to a temporary directory, commits it, runs the
real CLI, and checks the summary row, the exit code, the output and the files. The copy is
why a `go.mod` or `Cargo.toml` can be checked in here without `detect_layers` reporting this
repository as a Go or Rust project. `uv run --group test pytest integration -m go` runs one
layer locally. A case whose toolchain is missing skips there and fails under
`--require-tools`, which every CI step passes.

**Which tasks get a real run is asserted, not listed.** `tests/repo/test_integration_cases.py`
reads the same table, runs nothing, and fails for any registered task that no case runs and
no `[[elsewhere]]` or `[[exempt]]` entry accounts for. A strict `ok` case covers its task's
prerequisites too, because under `--strict` a skipping prerequisite is a failure. An
`[[elsewhere]]` entry names the workflow that still runs the task, and the test checks that
file really invokes `rhiza-task <task>` *outside a comment*: a comment naming a task is how the
prose list this replaces went stale. An `[[exempt]]` entry carries a reason.

The `[[elsewhere]]` entries are the jobs #253 left in YAML: `bundle-layer`, `extras-layer`,
`template-layer`, the dogfood `all`, the book and the paper. Moving one into a case means
deleting its entry, and the test fails if both exist. `clean` is the awkward one, because its
fixture needs a branch pushed and then deleted upstream, which a case cannot express yet.

`integration/` is Python outside `src/` too, and it is the one place the
`extra-source-folders` route does not reach, so `gates` checks it with its own
`uvx --with pytest mypy --strict`. Two reasons, both specific to it: the unit suite never runs
the harness, so listing it would put it beneath the coverage floor at zero; and the setting has
no exclusion, while the fixtures must be excluded — they are projects the cases run tasks
*against*. ruff still lints them, which is why they carry docstrings and annotations.

## House style

The comments here are unusually dense, and that is the convention rather than an accident.
The rule they follow: **say why, especially when the code looks wrong.** A
`--partial-match` flag, a `# nosec`, a
version pinned one patch above upstream — each carries the bug it prevents or the decision
it records. No block ranks C on cyclomatic complexity; one that has to should state why the
flat form is preferred over a decomposition.

The rule it is held to: **if the branch count grows, the comment states a ceiling.**
A growth rule without a limit is an open licence rather than a decision.

`_run_one` was the last C block, defended because its branches were one per `Status`, a closed
set. It is now three functions (#299): `_run_one` decides whether and when a task runs,
`_outcome` which `Status` it ends with, and `_measure` whether it measured anything. The
defence was that a split would put the outcomes in two places. Returning the `Result` avoids
that: `_outcome` decides every one, and `_run_one` records it in a single append.

Two earlier cases were the other C blocks, and both are now worked examples of a ceiling
being *honoured* rather than restated — which is the outcome this rule is for.

`Guard` and `Guard.check`, at C (14) and C (13): at one branch of headroom the comment
stopped claiming "deliberate", named a tuple of `(predicate, message)` as the
decomposition to reach for, and that decomposition is now `_clauses` — which brought the
class back into A. The lesson kept from it is about the *generator*: the property the flat
form was
really protecting was evaluation order — tool before file before folder before glob, each
only reached if the last was satisfied — which a lazily-consumed `yield` keeps and an
eagerly-built tuple of pairs would have lost. That, and needing no `self`, is why the
helper is module-level.

`Config.__post_init__`, at C (13): one branch per validated setting, which is *open-ended*
— every future setting adds one — so its comment named C (15), roughly two more settings,
as the point where per-group helpers win. #124 took it there at two branches of headroom
rather than waiting for the gate, and it now has no branches of its own: a flat sequence of
calls to
`_coerce_sequence_fields`, `_validate_layers`, `_validate_typechecker`,
`_validate_coverage` and `_validate_complexity_max`. The readable one-field-per-step order
survived; each step is just bounded. **A new validated setting now adds a call here and its
branches to its own helper**, which is what stops "one branch per validated setting" being
a growth rule at all.

**One correction that decomposition forced, and it matters because it is load-bearing
advice.** This file used to say the `Guard` helper was module-level because *radon scores a
class as the sum of its methods*, so a second method would relocate the figure and reduce
nothing. **That is wrong.** radon scores a class as the **mean** of its methods, so a small
method *lowers* the class score. The check is a two-method probe under `uvx radon cc -s`: a
lone method of 5 scores its class 6, and adding a second of 1 scores it **4**, not 6. So
`Config`'s five new helpers are *methods* — they need `self` — and the class score went
*down* rather than up. Prefer a module-level function when it needs no `self` or when
laziness matters, as `_clauses` does; not to dodge a class score that works the other way.

**Accumulation has a ceiling too, and it is one metric replacing another.** `complexity`
gates the worst *block*; nothing gated a module whose blocks are each defensible and
collectively a lot. #153 filled that with `radon mi -n C`, and #156 is the correction: MI
counts length, comments count as length, and dense comments are the house style two sections
up — so writing the note that explained the ceiling moved the figure **down**, 1.78 points
for 19 lines of prose with no branch touched. A gate the convention erodes is one people
raise rather than heed.

The measurement that settled it is the part worth keeping, because it says MI was not merely
fragile here but wrong: it ranked `config.py` B and `tasks/fences.py` A, while fences.py
carries *more* blocks at rank B or worse and the same total complexity. So the ceiling is now
a count of blocks at CC ≥ 6 per module — `.github/scripts/accumulation_ceiling.py`, run from
the `gates` job, prose-insensitive by construction. It fails when a
module *reaches* the ceiling, over the same folders as the other gates. **That is the
point to decompose, not the point to raise the number**, which is the same rule this section
already states for a block's own figure. The lesson generalises past radon: when a gate and
the convention it runs beside pull in opposite directions, one of them is measuring the wrong
thing, and it is worth finding out which before adjusting either.

Like the layering invariant above, this one is gated: `rhiza-task complexity` fails on
any block above `complexity_max`, which `pyproject.toml` leaves at the shipped 15, and
`ci.yml`'s `gates` job names it. So a ceiling a comment commits to is read back by a build
rather than by a reader who remembers to — which is the whole reason
`Config.__post_init__`'s note could say "roughly two more settings" and be held to it.
`uvx radon cc src -a -s` remains how you read the figures by hand, and the gate reports the
worst *block*, classes included. No block ranks worse than B, and no
class worse than A. Both of those are claims a refactor either preserves or visibly
breaks; the integers behind them are not restated here, because that is what the command
above is for.

### Which figures this file is allowed to quote

That last paragraph used to restate four measured numbers, and it is the reason this section
now has a rule. A measured figure in prose is **read back by nothing**: `docs-examples` doctests
a `pycon` fence, `test_doctests.py` evaluates a `>>>`, and `complexity` reads its ceiling
back from a build — but a block score written into a sentence is discipline alone, and the
discipline failed three times in three consecutive reviews. Twice the wrong number was
introduced *by the edit that was correcting a different wrong number*, and once the file
contradicted itself, with the newer statement being the wrong one. Every gate was green
throughout, because no gate was looking.

So the rule, and it is about *which* figures rather than about being careful:

> **Quote a figure only when it cannot drift.** Historical figures — what a block scored
> *before* a decomposition — record a decision and are immutable. Configured figures — the
> `complexity_max` of 15, the coverage floor of 100 — live in `pyproject.toml`, and a gate
> fails when the code disagrees with them. **Current measured state gets a claim, not an
> integer:** "the only block still ranking C", "no class worse than A", "the fences which
> print are the fences which are doctested". Name the command that reads the live value and
> stop there.

The three figures left in this section are all of the first two kinds. A claim of the third
kind is worth more than the integer it replaces, because it says what the number was *for* —
and a refactor either preserves it or visibly breaks it, which an integer transcribed into a
sentence does neither.

Gating the prose instead was considered and not done: it means a bespoke parser for one
file's sentences, plus a public task name on a published CLI, to police figures that mostly
did not need to be there. Deleting them was cheaper and removes the failure surface rather
than watching it.

**A comment explains the code it sits on, and claims nothing about the rest of the
repository.** Most stale comments that reviews found were not about their own code: "the only
vector that pins", "nothing here proves", "the four C-ranked blocks elsewhere". Each was true
until somebody changed the other place, with no reason to look here. So leave out *only*,
*nothing else*, *nowhere* and counts of things defined elsewhere, or have a test make the
claim. A sentence cannot be compared with code, so `tests/repo/test_quality_review.py` holds the
number of such claims instead: it may fall and not rise.

When changing such code, update the comment with it. A stale comment is worse than none:
`ci.yml` once asserted that `rhiza-task fmt` skipped for want of a pre-commit config, for
several commits after that config was added.

One placement rule the convention has to bend to: a suppression comment's reason goes
*above* the line, never after the marker. bandit reads everything following `# nosec` as a
comma-separated list of test IDs, so `# nosec B404 - fixed argument vectors` cost six
`Test in comment:` warnings per occurrence. For the same reason the prose explaining it
must not spell the marker itself — bandit scans every comment for it, wherever it sits.

Docstring coverage is enforced at **100% over `src/` *and* `tests/`** — test functions and
fixtures need docstrings too, with an `Args:` section for every parameter.

## Commit types are release evidence, not decoration

`/rhiza:release` deliberately refuses to recommend a bump. It prints the `patch`/`minor`/
`major` candidates with the commit counts behind each and stops, because whether a change is
breaking is a judgement about API-stability intent that no log records. That design has a
consequence for how commits are written here: **the log is the only evidence the human
choosing the version gets.** A conventional type that understates a change silently biases
that choice, and `uvx git-cliff --bumped-version` — which some other flow may reach for —
would derive the understated answer outright.

So one rule, and it is about gates specifically because this package *is* gates:

> **A change that makes a gate reject input it previously accepted is `feat:`, and needs at
> least a `minor`** — even when it reads like a fix, and even when it closes a bug.

The failure it prevents: a consumer upgrades on what they were told was a patch, a gate they
never touched goes red, and it reads as a regression rather than as the gate working. Three
changes landed as `fix:`/`refactor:` before this was written down — `docs-examples` gaining
`toml` and `yaml` (#107), then README's data fences (#112), then a crashed yaml checker
failing instead of skipping (#111). All three are strictness increases; none says so in its
subject line. See #115.

That was discharged by **v1.1.0**, a `minor` carrying an `⚠️ Upgrade note` at the top of its
`CHANGELOG.md` section that names all three. The dated reminder that stood here is gone, as it
said it would be.

Two things that release established, both worth keeping. **`git-cliff` files a strictness
increase wherever its commit type puts it, so the upgrade note is always manual** — and
`CHANGELOG.md` is where to put it, because `rhiza_release.yml` generates the *GitHub release
body* separately with `git-cliff --latest` from commits, so a note added here does **not** reach
it. And **`git-cliff --prepend` eats this file's `# Changelog` heading**: prior sections survive,
the title does not, so restore it and diff before committing. Both of v1.1.0's prepends did it.

### What counts as public, when the question is a name rather than a gate

The rule above is about gate *strictness*, and v1.4.1 found the gap it leaves: that release
renamed `tasks/setup.py`'s `CHECKS_EXECUTABLE_BIT` to `POSIX` under a **patch**. Nothing
imports it and no consumer could have noticed, but nothing written down said so either, and
the answer was being decided per change by whoever was making it. #154 is where it was
settled, and the split is not new — it is what the repository already documents, now said
out loud:

> **Public: the task names, their flags, and the five modules `docs/api.md` documents**
> (`spec`, `uv`, `config`, `runner`, `cli`). **Internal: `settings`, and everything under
> `tasks/`.**

Both halves are checkable rather than asserted. `__init__.py`'s `__all__` exports
`__version__` and nothing else; `docs/api.md`'s table lists exactly those five modules and no
task module; and `adding_a_task.md` — the one page telling a consumer to import anything —
imports from `spec` and `uv`. A task is reached by *name*, through the CLI, which is why
renaming a task, dropping one of its flags, or changing what a setting is spelled is
breaking, while renaming the Python object behind it is not.

So: a module-level name under `tasks/` may be renamed in a `refactor:` or alongside the
`fix:` that motivated it, with no minor. A name in those five modules may not — `Config`,
`Guard`, `task`, `uvx` and their kin are what `adding_a_task.md` teaches, and moving one is a
`feat!:` at least. **The underscore prefix is not the signal here**; layering rule 4 governs
who may import a private name across a module boundary *inside* this package, which is a
different question from what a consumer may rely on, and a name can be public to the fourth
rule and internal to this one. `install_hooks` is exactly that: public because three sibling
modules need the same spelling, internal because no consumer was ever told it exists.
