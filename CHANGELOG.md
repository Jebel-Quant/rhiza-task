# Changelog

## [2.0.0] - 2027-01-02

> ⚠️ **Upgrade note.** pytest-rhiza is gone, and `rhiza-test` does its work itself. A project that
> sets `rhiza-checks` or `extra-rhiza-checks` in `rhiza.toml` or `[tool.rhiza-task]` has to take
> them out: they are errors now, and stop every task. `pytest-rhiza` there only causes a warning.
> The task `test-pyproject` is now `release-state`. `docs/configuration.md` lists what replaces
> each check; `test_test_suite`, `test_cargo_toml` and `test_go_module` have no replacement.
>
> Some gates can also reject what used to pass -- the check working, not a regression.
> `rhiza-test` runs the `pycon` examples in `README.md`, parses its `python` and `bash` ones, and
> runs the examples in docstrings with pytest. In a Python project it also fails when a version
> has been on the default branch for more than `release_grace_days` (3) without a tag. `links`
> follows links to a heading in `README.md` and `CONTRIBUTING.md`. `book-nav` names the pages in no
> menu, as a warning unless `book_nav_strict` is set. To defer all of it, pin `rhiza-task<2`.

### 🚀 Features

- [**breaking**] Check the code in README.md in rhiza-test (#504)
- [**breaking**] Run the examples in docstrings with pytest (#505)
- [**breaking**] Stop running test_release_tags (#506)
- [**breaking**] Check the links and the menu of the docs without pytest-rhiza (#507)
- [**breaking**] Check the version against its release tags without pytest-rhiza (#508)
- [**breaking**] Remove pytest-rhiza (#509)

### 📚 Documentation

- Say what replaces the checks pytest-rhiza drops (#503)

### ⚙️ Miscellaneous Tasks

- Check the workflows with arbitre instead of actionlint (#501)
- Leave the workflow rules to arbitre, and drop test_workflows (#502)

## [1.22.0] - 2026-12-31

### 🚀 Features

- Turn on opt-in rhiza checks without repeating the default ones (#499)

### 🧪 Testing

- Sort the test files into folders (#496)
- Split the mixed test files by module, and drop two obsolete tests (#497)
- Use pytest-rhiza 0.10.0 and its workflow and documentation checks (#498)

## [1.21.0] - 2026-12-30

> ⚠️ **Upgrade note.** Several gates reject what used to pass -- the check working, not a
> regression. Go `coverage` fails when it cannot read a total, where it warned and passed.
> `test`, `coverage` and `test-minimal`, and Rust `coverage`, skip when their report cannot be
> read, so they fail under `--strict`. `doctor` needs uv 0.9.0, because `test-lowest` or
> `test-minimal` can change or leave a `uv.lock` on versions before it. And a settings file in
> which `tool.rhiza-task` is not a table is an error, where it used to be ignored.
>
> More tools are pinned, so a gate can also give a different verdict once. `test` and `coverage`
> run pytest and its plugins at exact versions, whatever the project locks. `cargo-tools`
> replaces other versions in your own cargo folder, and `go-tools` those in `bin/`, where it
> fails on a file that go did not build. go-licenses moves to v2, with a newer licence
> classifier. zensical, genbadge and cyclonedx-bom are exact too; `zensical-version` still
> chooses another. To defer all of it, pin `rhiza-task<1.21`.

### 🚀 Features

- Let dependabot raise the Go tool versions (#453)
- Move go-licenses to v2.0.1, which drops go-git.v4 (#462) (#468)
- Fail Go coverage when the floor cannot be checked (#465) (#471)
- Pin the cargo tools the Rust gates install (#463) (#472)
- Pin pytest and its plugins for the test gate (#467) (#473)
- Replace Go tools in bin/ whose version differs from the pin (#474) (#477)
- Pin zensical, genbadge and cyclonedx-bom, and reject broken settings files (#484, #485) (#486)
- Require uv 0.9.0 in doctor and test it in CI, and fix three comments (#487, #488) (#489)
- Fail on a report nobody can read, and add tests for what quality reviews kept finding (#490)

### 🐛 Bug Fixes

- Report a tool that cannot be started in one line, and correct six comments (#491, #492) (#493)

### 📚 Documentation

- Correct five statements that no longer match the code (#456) (#459)
- Correct four lines on outcomes, C-ranked blocks and job time limits (#464) (#469)
- Correct two notes that say only benchmark pins its tools (#475) (#478)

### 🚜 Refactor

- Split the nav check and the archive readers out of book and dist (#458) (#461)
- Move the settings readers out of config into their own module (#476) (#479)

### 🧪 Testing

- Check what quality reviews find by reading, and record the public API (#494)

### ⚙️ Miscellaneous Tasks

- Set a timeout on every job (#457) (#460)
- Pass UV_EXTRA_INDEX_URL through env in the release workflow (#466) (#470)

### 💼 Other

- Bump typer from 0.29.5 to 0.30.1 in the python group (#454)
- Pin the release tools, and fix three comments and two tests (#480, #481, #482) (#483)

## [1.20.0] - 2026-12-29

> ⚠️ **Upgrade note.** This release needs Python 3.11.4 and typer 0.16. Several gates also reject
> what used to pass -- the check working, not a regression. `docs-examples` checks fences it used
> to miss (`~~~`, a space before the language, in lists and in block quotes) and fails on a fence
> that is never closed. `rhiza-test` and `test-pyproject` run pytest-rhiza 0.9.0, which refuses,
> for example, a `pyproject.toml` without dependency groups; the `pytest-rhiza` setting keeps an
> older one. `test`, `coverage`, `test-lowest` and `hypothesis-test` run suites named `*_test.py`.
> `audit` runs under the project's Python and can report advisories it missed, but leaves out
> extras and groups that `uv-sync-args` does not select. Go `coverage` no longer rounds up to the
> floor. `book` fails when `site_dir` in `mkdocs.yml` differs from `book_output`. Outside the
> gates, `clean`, `docker-clean`, `doctor`, `workflow-status` and `latest-release` now fail on
> errors they used to pass over.
>
> Three more change what runs: the Go tools are pinned and always run from `bin/`, `serve` listens
> on localhost only, and `book` writes reports and notebooks below `docs_folder`, which must match
> `docs_dir` in `mkdocs.yml`. To defer all of it, pin `rhiza-task<1.20` -- but in 1.19.0 and
> earlier `clean` can delete files that git tracks in `build/` or `dist/` (#358), and `serve`
> listens on every network interface (#436).

### 🚀 Features

- Fail book when the site is built outside book_output (#360) (#366)
- Pin the Go gate tools (Jebel-Quant/rhiza#2029) (#370)
- Run test suites named *_test.py (#371) (#377)
- Check every python fence markdown renders (#384) (#392)
- Fail on unclosed fences and on Go coverage just below the floor (#402, #403) (#408)
- Check fences in lists and block quotes in docs-examples (#410) (#414)
- Audit under the project's Python, and run the pinned Go tools (#430-#434) (#435)
- Run the pytest-rhiza 0.9.0 checks by default (#451)

### 🐛 Bug Fixes

- Keep build artifacts that git tracks in clean (#358) (#364)
- Run Rust doctests only where a target has them (#359) (#365)
- Read .python-version the way uv does (#361) (#367)
- Stop todos following symlinks (#362) (#368)
- Handle non-ASCII text outside UTF-8 locales (#363) (#369)
- Drop outdated reports from the book and follow docs_folder (#372) (#378)
- Keep print and summary lines in one piece (#373) (#379)
- Tell an unknown task from a KeyError inside a task (#374) (#380)
- Skip serve when there is no built book (#375) (#381)
- Leave cargo's target folder out of todos (#376) (#382)
- Correct seven quality findings in tasks, cli and docs (#383, #385-#390) (#399)
- Correct five quality findings in tasks and the uv layer (#400, #401, #404-#406) (#407)
- Stop clean deleting tracked files when git fails, and two output defects (#409, #411, #412) (#413)
- Drop deleted notebooks from book, report gh failures, and four smaller defects (#415-#420) (#421)
- Ignore every go.work module in license, keep benchmarks out of stress, and five smaller defects (#422-#428) (#429)
- Serve on localhost only, need Python 3.11.4, and four smaller defects (#436) (#437)
- Keep a release a draft when its files cannot be downloaded, and three smaller defects (#438-#441) (#442)

### 📚 Documentation

- Correct the notes on the paper, manual pins and the gates job (#448) (#449)

### 🧪 Testing

- Compare the docs, workflows and import layers with the code, and correct the docs and the paper (#443) (#444)
- Fail when a limit, pin, CI step or task contract is loosened, and run all under --strict (#445) (#446)
- Fail when no test notices a changed operator in src (#445) (#447)

### 💼 Other

- Bump python-dotenv from 1.2.4 to 1.2.5 in the python group (#450)

## [1.19.0] - 2026-12-28

> ⚠️ **Upgrade note.** Three changes reject what used to pass -- the check working, not a
> regression. A `book_output` that is the repository root, lies outside it, or overlaps `.git`
> or another configured folder is an error, and it stops every task that loads the config:
> `book` deletes that folder before building, so such a value deleted the repository or its
> sources. `book-nav` reads unindented lists, quoted paths and trailing comments, so it can now
> fail on a missing page in an `mkdocs.yml` it used to skip. And `hypothesis-test` skips when no
> property test is collected, so it fails under `--strict`, `book --strict` included. Two more
> change what runs: `clean` also removes a custom `book_output`, unless it holds files tracked
> by git, and `deptry`, `interrogate`, `pip-licenses`, `radon` and `semgrep` are pinned by
> default, each with a `*_version` setting. To defer all of it, pin `rhiza-task<1.19` -- but
> 1.18.0 and earlier have three bugs that delete what they should not: `clean` can delete
> unpushed branches (#325), `test` and `coverage` delete `.coveragerc` (#333), and `book` acts
> on an unsafe `book_output` (#334).

### 🚀 Features

- Pin deptry, interrogate, pip-licenses, radon and semgrep (Jebel-Quant/rhiza#2003) (#313)
- Resolve a layered task's prerequisites in its own layer (#314) (#320)
- Refuse a book_output that book could not safely delete (#334) (#338)
- Read unindented, quoted and commented nav entries in book-nav (#335) (#339)
- Skip hypothesis-test when no property test is collected (#344) (#348)

### 🐛 Bug Fixes

- Read and write text files as UTF-8 (#315) (#321)
- Stop clean deleting unpushed branches by commit subject (#325) (#329)
- Keep square brackets in CLI messages (#326) (#330)
- Keep .coveragerc when clearing stale coverage data (#333) (#337)
- Let update be retried at the same template ref (#336) (#340)
- Derive a docker image name docker accepts from the folder (#341) (#345)
- Pass go_flags to go vet before the package pattern (#342) (#346)
- Find a presentation_file in a subfolder (#343) (#347)
- Pass each cargo command the cargo_flags it accepts (#349) (#353)
- Leave every workspace member out of the audit export (#350) (#354)
- Stop Marp waiting on stdin (#351) (#355)
- Clean and skip the configured book_output (#352) (#356)

### 📚 Documentation

- Correct stale maintainer notes in CLAUDE.md and spec.py (#318) (#322)
- Say that typechecker = "both" fails when either checker does (#317) (#323)
- Make SECURITY.md match the repository's settings (#316) (#324)
- Remove stale pin counts from the bumpversion comment (#327) (#331)

### 🧪 Testing

- Move the docs-examples tests to their own file (#328) (#332)

### 💼 Other

- Bump hypothesis from 6.177.1 to 6.179.0 in the python group (#319)

## [1.18.0] - 2026-12-27

> ⚠️ **Upgrade note.** Two changes reject configuration that used to be accepted, and one gate can
> now fail where it passed -- the check working, not a regression. A name in `rhiza.toml` or
> `[tool.rhiza-task]` that is not a setting is an error, where it used to be ignored and leave
> the default in force; the environment and `.rhiza/.env` stay lenient about names. A value of
> the wrong type is an error in every layer: quote text (`python_version = "3.13"`), not numbers
> (`coverage_fail_under = 95`). And `marimo-validate` runs each notebook in the environment its
> PEP 723 header declares, so a notebook whose header lacks an import now fails even if the
> project has it; add the dependency to the header. To defer all three, pin `rhiza-task<1.18`.

### 🚀 Features

- *(book)* Export up to four notebooks at the same time (#286)
- *(config)* Reject unknown settings in rhiza.toml and [tool.rhiza-task] (#287) (#294)
- *(config)* Reject a setting whose value has the wrong type (#296) (#301)
- *(release)* Add the publisher guards as tasks (#300)
- Support Python 3.15 (#306)

### 🐛 Bug Fixes

- *(cli)* Report invalid config in one line from every command (#288) (#292)
- *(marimo-validate)* Run notebooks from their PEP 723 header (#311)

### 📚 Documentation

- Match the task table and the 'outside all' prose to the registry (#290) (#293)
- Drop the stale counts from comments and docstrings (#297) (#302)
- Say which gates sit outside all and what enforces the layering (#298) (#304)

### 🚜 Refactor

- *(runner)* Decide a task's outcome in one function, below rank C (#299) (#305)

### 🧪 Testing

- Cover the uninstalled-version fallback and drop its coverage exclusion (#291) (#295)

### 🛡️ Security

- Bump step-security/harden-runner (#308)

### 💼 Other

- Bump the python group with 2 updates (#284)
- Bump actions/upload-pages-artifact (#285)
- Bump typer from 0.29.4 to 0.29.5 in the python group (#307)

## [1.17.1] - 2026-12-20

### 🐛 Bug Fixes

- *(typecheck)* Pin mypy to ==2.5.0, as ty and bandit are (#282)

## [1.17.0] - 2026-12-20

### 🚀 Features

- Add extra-source-folders, so the Python gates can measure more than the package (#272) (#273)
- Reject extra_source_folders entries that overlap source_folder or each other (#274) (#276)

### ⚙️ Miscellaneous Tasks

- Measure .github/scripts through extra-source-folders instead of a separate mypy step (#275) (#277)
- Correct the stale pip-audit comment in weekly.yml (#278) (#279)

### 💼 Other

- Bump hypothesis from 6.170.28 to 6.171.0 in the python group (#271)

## [1.16.0] - 2026-12-12

### 🚀 Features

- Add test-minimal, the import gate with core dependencies only (#266)

### 📚 Documentation

- Shorten the README to what rhiza-task does (#264)

### ⚙️ Miscellaneous Tasks

- Move the language-layer jobs into a fixture-based integration suite (#253) (#265)
- Run test-minimal on rhiza-task itself (#268) (#269)

### 🛡️ Security

- Bump step-security/harden-runner (#263)

### 💼 Other

- Bump hypothesis from 6.170.27 to 6.170.28 in the python group (#262)

## [1.15.0] - 2026-12-05

### 🚀 Features

- Pin bandit via bandit_version and record why the other gate tools float (#242) (#243)
- Add an opt-in audit task for Python dependency advisories (#244) (#247)
- Add a links task and run ci.yml's link check through it (#246) (#248)
- Add go:complexity and rust:complexity so complexity_max applies outside Python (#245) (#251)
- Drop the rhiza-test deselection of a pytest-rhiza check removed before v0.4.0 (#256) (#257)
- Bump the pytest-rhiza pin from v0.7.0 to v0.7.2 (#255) (#258)

### ⚙️ Miscellaneous Tasks

- Run python-layer on macOS as well as Linux and Windows (#254) (#259)
- Run the whole Go and Rust layers against a real toolchain (#252) (#260)

### 💼 Other

- Bump hypothesis from 6.170.17 to 6.170.27 in the python group (#250)
- Bump astral-sh/setup-uv (#249)

## [1.14.0] - 2026-12-02

### 🚀 Features

- Dist-check and sbom in every language layer (rhiza#1847) (#240)

## [1.13.0] - 2026-12-02

> ⚠️ **Upgrade note.** Three changes make gates fail where they used to pass -- the gate working, not a
> regression. `semgrep` runs with `--error`, so findings fail the gate instead of printing and
> exiting 0. `typecheck`, `security`, `docs-coverage`, `complexity`, `coverage` and `semgrep`
> now skip when `source_folder` holds no `*.py` (`no *.py below 'src'`), where they used to run
> against nothing and report `ok` -- so under `--strict` that is a failure; fix `source_folder`,
> or drop the gate from your strict run. And gates now print what they measured
> (`ok  test  412 tests`): under `--strict` a gate that measured **zero** fails -- Python `test`
> running 0 tests, any layer's `coverage` covering 0 files, or `complexity` scoring 0 files.
> Python `test` now also writes `_tests/junit.xml`. Task authors can return
> `rhiza_task.spec.Measured` from a body to report a count of their own.

### 🚀 Features

- Fail the semgrep gate on findings by passing --error (#231) (#233)
- Require Python below source_folder before the source gates run (#236) (#237)
- Report what a gate measured, and fail a zero count under --strict (#236) (#238)

### 🐛 Bug Fixes

- Raise the injected pytest floor to 9.1.0 (#234)

### 📚 Documentation

- *(CLAUDE.md)* Rhiza-test does execute src doctests (#230)

### 💼 Other

- Bump typer from 0.29.2 to 0.29.3 in the python group (#235)
## [1.12.0] - 2026-11-27

> ⚠️ **Upgrade note.** Two gates can now fail where they used to pass -- the gate working, not a
> regression. `test`, `coverage` and `test-lowest` pass `--timeout=60` to pytest, so a test
> running longer than a minute now fails even if your `pytest.ini` set no `timeout`; raise
> `test_timeout` in `[tool.rhiza-task]`, or set it to `0` to turn the timeout off. And
> `typecheck` runs `ty check --error-on-warning`, so on a `ty_version` whose default let a
> warning-only run pass, warnings now fail the gate; fix them or pin `rhiza-task<1.12`.

### 🚀 Features

- Pass --timeout from the test task and pin ty's warning exit with --error-on-warning (#228)

## [1.11.0] - 2026-11-25

### 🚀 Features

- Joss task compiling a JOSS Markdown paper with the journal's inara image (#147) (#217)

### 🐛 Bug Fixes

- *(deps)* Run deptry in the project environment so import names resolve (#222) (#223)

### 📚 Documentation

- List template-layer and dist-check in CLAUDE.md's CI jobs (#215) (#216)

### 🧪 Testing

- Assert layering rule 4 over the AST, and test _coerce through Config.load (#224) (#225)

### 🛡️ Security

- Bump step-security/harden-runner (#218)

### 💼 Other

- Bump the python group with 2 updates (#219)
- Bump the python group with 2 updates (#221)
- Bump the actions group with 2 updates (#220)

## [1.10.0] - 2026-11-08

### 🚀 Features

- Dist-check task validating built distributions before publishing (#212)

## [1.9.1] - 2026-11-02

### 🐛 Bug Fixes

- *(benchmark)* Bump pytest-benchmark pin to 5.3.1, which works with pytest 9.2 (#210)

### 🛡️ Security

- Bump the actions group with 4 updates (#207)

### 💼 Other

- Bump hypothesis from 6.168.5 to 6.170.0 in the python group (#205)
- Bump hypothesis from 6.170.0 to 6.170.8 in the python group (#206)
- Bump the python group across 1 directory with 2 updates (#208)
- Bump the actions group across 1 directory with 2 updates (#209)

## [1.9.0] - 2026-10-16

> ⚠️ **Upgrade note.** Two gates now check examples they used to pass over, so a repository
> whose transcripts have gone stale can go red on upgrade -- the gate working, not a regression.
> `docs-examples` now runs every `pycon` fence under `docs/` as a doctest (one per file, shared
> namespace, `ELLIPSIS`); before, those fences were counted as unchecked. And the default
> `pytest_rhiza` pin moves to v0.7.0, whose `rhiza-test` doctests the `pycon` fences in
> `README.md`. Fix the stale output, flag a fence `+RHIZA_SKIP` to leave it out, or pin
> `rhiza-task<1.9`. In the other direction, `result` blocks are no longer executed or diffed:
> they are named as `N result` on the unchecked line, so convert `python` + `result` pairs to
> `pycon` to keep them checked.

### 🚀 Features

- *(docs-examples)* Doctest pycon fences
- *(docs-examples)* Retire result-block diffing to bring fences.py under the accumulation ceiling (#196)
- Bump the pytest-rhiza pin to v0.7.0, which doctests README pycon fences

### 🐛 Bug Fixes

- Print usage when accumulation_ceiling.py has no report path (#197)

### 📚 Documentation

- Convert python + result example pairs to pycon

### 🛡️ Security

- Bump the actions group with 4 updates

### 💼 Other

- Bump the python group with 2 updates
- Bump the python group with 2 updates
## [1.8.1] - 2026-09-28

### 🚀 Features

- List leaves out bundles the repository does not use

### 🐛 Bug Fixes

- Key uv's build cache on git so the editable version tracks commits and tags (#187)

### 💼 Other

- Bump astral-sh/setup-uv in the actions group
- Bump hypothesis from 6.168.0 to 6.168.1 in the python group

## [1.8.0] - 2026-09-15

### 🚀 Features

- Forward GH_PAT and UV_EXTRA_INDEX_URL to docker-build as BuildKit secrets

### 💼 Other

- Bump the python group with 2 updates
- Bump hypothesis from 6.167.1 to 6.168.0 in the python group
- Bump astral-sh/setup-uv in the actions group

### 🛡️ Security

- Bump the actions group with 2 updates

## [1.7.0] - 2026-09-07

### 🚀 Features

- *(config)* Add a deploy_pages setting
- Derive the version from the git tag (#160)
- Bump the pytest-rhiza pin to v0.6.0, which accepts a dynamic version

## [1.6.0] - 2026-09-04

> ⚠️ **Upgrade note.** `typecheck` now provisions `ty` and `mypy` at the versions
> `[tool.rhiza-task]` declares (`ty_version`, `mypy_version`) instead of resolving whatever
> is newest. If your machine was quietly supplying an older `ty` through the project
> environment, the gate may report diagnostics it did not report before -- the checker
> changed, not your code. Set `ty_version = ""` to go back to newest-available.

### 🚀 Features

- Provision the typecheckers at a configured version
- Add `test-lowest`, the floors gate as a task

### 🐛 Bug Fixes

- Clear pre-commit's legacy hook so `git commit` works after the upgrade

## [1.5.0] - 2026-08-31

### 🚀 Features

- Make the docstring floor a setting instead of a literal 100
- Add `update`, the template sync as one command

### 📚 Documentation

- Hold config.py's maintainability rank at a gated ceiling
- Say what counts as public when the question is a name
- Point the zensical link at the project's own org

### 🧪 Testing

- Close the four subprocess doors the uv fixture cannot reach
- Derive the subprocess guard's scope instead of listing it
- Match process starters by shape instead of listing them
- Bring .github/scripts inside typecheck and give the ceiling a test

### ⚙️ Miscellaneous Tasks

- Run clean, coverage, paper-clean and test-pyproject for real
- Measure accumulation directly instead of through radon's MI
- Run the python layer on Windows, and state where the line falls
- Publish the coverage report this repo already measures

## [1.4.1] - 2026-08-27

### 📝 Note

**`setup` now runs `local-setup.sh` on Windows**, handed to git-bash's `sh` rather than
exec'd. It is a patch because it can only improve on an already-red job — `install` names
`setup`, so a hook on a `windows-latest` leg failed every gate before this — but a hook that
never started now executes there. A hook that assumed it would only ever run on POSIX should
be read once before upgrading.

### 🐛 Bug Fixes

- Run the setup hook through sh where the platform cannot exec it

## [1.4.0] - 2026-08-25

### 🚀 Features

- Run a repo-owned setup hook as part of install

### 🐛 Bug Fixes

- Do not ask an executable question Windows cannot answer
- Reach both executable-check branches without patching os.name

## [1.3.1] - 2026-08-23

### 🐛 Bug Fixes

- *(ci)* Keep the workspace when pushing to the paper branch
- *(ci)* Pin tectonic's cache path instead of inferring it
- *(ci)* Run the paper workflow when its action changes

## [1.3.0] - 2026-08-23

### ⚠️ Upgrade note

**`rhiza-task paper` compiles with [tectonic](https://tectonic-typesetting.github.io/), and
no longer with a TeX distribution's driver.** A machine that could build the paper before and
has no tectonic will now report `skipped  paper  tectonic not found` instead of producing a
PDF — a machine that previously succeeded, so this is breaking even though the gate reports it
as a skip rather than a failure. [Install tectonic](https://tectonic-typesetting.github.io/en-US/install.html)
— `brew install tectonic`, `cargo install tectonic`, or a release binary; note that Ubuntu does
not package it, which is what CI here installs a pinned tarball for — or pin `rhiza-task<1.3`.

What the trade buys, and what it costs:

- **One binary instead of a distribution plus a package list.** The old install asked each
  workflow to name the TeX packages the document happened to cite, and this repository carried
  two such lists — one per workflow, compiling the same document, with nothing checking that
  they agreed. tectonic resolves what the document cites from its own bundle, so there is no
  list to diverge.
- **The argument vector is the document and one flag.** Convergence and bibtex are tectonic's
  own loop rather than a driver's, and there is no interaction mode to pin because tectonic
  never prompts. `--keep-logs` is the flag, kept because tectonic writes only the PDF by
  default and the log is what you upload when a CI compile fails.
- **A cold cache needs the network**, where a provisioned distribution did not. The cache is
  per-machine and survives between runs, so it is a first-run cost; both workflows here now
  cache it.

**`rhiza-task paper-clean` no longer guards on a tool, and no longer sweeps by extension.**
tectonic has no clean subcommand, so the task deletes the artifacts itself — which makes it the
one task in the section that works on a machine that cannot build the paper at all. It removes
the PDF and auxiliary files **belonging to the folder's top-level `.tex` documents**, so a
committed `diagram.pdf` with no `diagram.tex` now survives a clean that would previously have
been the driver's business. If you relied on `paper-clean` clearing every `.pdf` in the folder,
it no longer does.

**`rhiza-task doctor` no longer probes for GNU make**, and has no optional tier left. It names
uv and git, and a miss is a failure. `doctor.mk` required make because the whole task layer was
make; this package has none, and nothing in the registry needs it. Every other binary the
package reaches for — docker, gh, git-lfs, tectonic, marp — is a `Guard` on the task that wraps
it and reports itself on that task's `skipped` line with an install URL, which is where an
optional prerequisite belongs. `Tool.required` is gone from `rhiza_task.tasks.doctor` with it.

### 🚀 Features

- Compile the paper with tectonic, and stop probing for make

### 🐛 Bug Fixes

- *(ci)* Install tectonic from a pinned release, not from apt

### 📚 Documentation

- Add a total-downloads badge, and record what it counts

## [1.2.0] - 2026-08-22

### ⚠️ Upgrade note

**The `mutation` task is gone.** `rhiza-task mutation` now exits with the CLI's unknown-task
error, and `make mutation` falls through the shim's `%:` catch-all to the same error. That is
the intended outcome rather than a regression: the ecosystem no longer offers a mutation gate.

It is a removal rather than a port, and the reasons are worth stating because they decide
what a consumer should do instead:

- **The task had been broken since mutmut 3 shipped.** Its vector passed
  `--paths-to-mutate`, `--tests-dir` and the `html` subcommand, all three of which mutmut 3
  removed, and it provisioned `mutmut` unpinned — so the breakage was time-triggered rather
  than version-triggered, and reached every consumer at every pin with no sync involved.
- **The replacement is not a flag rename.** mutmut 3 takes source paths from a
  `[tool.mutmut]` table and offers no CLI path for them, so a port means either requiring
  every consumer to declare that table or writing into their `pyproject.toml` — and the HTML
  report the task relocated no longer exists, its successor being `export-cicd-stats` JSON.
- **Nothing invoked it.** No `all` named it, and the guarded upstream workflow was unset in
  every repository we could see, so the port would have been paid for here and verified
  nowhere.

A repository that wants mutation testing runs mutmut directly: declare
`[tool.mutmut] source_paths = [...]` and run `uvx --from mutmut mutmut run`. Nothing in
rhiza-task reads or writes that table.

This is a **minor** and not a major, which is a deliberate call rather than an oversight:
the generated list below marks the removal `[**breaking**]`, and it is one — a task name
that resolved now errors. It landed as a minor because the gate had not worked since mutmut
3 shipped, so no consumer had a working invocation to lose. If you pin `rhiza-task` and
invoke `mutation`, this release is breaking for you regardless of its number.

### 🚀 Features

- Let an empty pytest_rhiza run the checks from the project itself
- [**breaking**] Remove the mutation task, and every trace of it

### 🐛 Bug Fixes

- Leave no partial report when mutation's relocation fails

### 🚜 Refactor

- Decompose Config.__post_init__ into per-setting validators

### 📚 Documentation

- Diff layers.md's shadowing example, and correct the radon claim
- Correct three stale figures in CLAUDE.md's House style section
- Quote only figures that cannot drift, and say which those are
- Stop giving a total for uv.py's entry points, and name capture

### ⚙️ Miscellaneous Tasks

- Run the testing-extras vectors against a real toolchain

## [1.1.0] - 2026-08-21

### ⚠️ Upgrade note

`docs-examples` checks more than it did at v1.0.0, so a repository whose documentation passed
that gate can see it go red on upgrade without having changed anything. That is the gate
working, not a regression. Three changes compound:

- **`toml` and `yaml` fences are parsed**, where they were previously counted as uncheckable.
  A malformed configuration example under the docs folder now fails.
- **`README.md`'s `toml` and `yaml` fences are checked too.** Its `python` and `bash` fences
  remain pytest-rhiza's, under `rhiza-test`, so no fence is checked twice.
- **A yaml checker that crashes now fails** instead of reporting "parser unavailable", which
  passed.

To see what a repository would report before upgrading, run `uvx rhiza-task@1.1.0 docs-examples`
against it.

This note is here because the three changes landed as `fix:` and `refactor:` commits, so the
generated sections below file them where a reader does not look for a behaviour change. The
convention that a gate getting stricter is a `feat:` was written down after the fact, in
`CLAUDE.md`.


### 🚀 Features

- *(book)* Add the mkdocs book, built by the existing book task
- Gate the docs tree's fenced examples, and correct four drifted figures

### 🐛 Bug Fixes

- *(bumpversion)* Relock, and carry uv.lock through the bump
- *(runner)* Propagate the failing task's own exit status
- Contain *_folder settings, record the unwired gates, fold a deferred import
- *(security)* Stop the security gate warning about this repo's own suppressions
- Reject a --root that is not an existing directory
- Stop publishing local build paths in the book's reports
- Close the seven findings from the quality run
- Decompose Guard to A (5), and retire the orphaned Scorecard comments
- Close the three findings from the quality run
- Close the three regressions the quality re-run found
- Check README's data fences, which nothing was checking
- Bump the version pins in docs/, not just README.md
- Let a release PR go green by deselecting the tag-version check

### 💼 Other

- Add a pre-commit config, so fmt measures something
- Raise the coverage floor to 100, and make the stronger claim it unlocks
- Automate the pins, test the parsing, and write down the invariants
- Bump the actions group with 3 updates
- Pin this repo's typechecker rather than inheriting the default
- Run both typecheckers, and fix the one finding mypy --strict adds

### 🚜 Refactor

- Promote the name normaliser, and record why Python's security gate differs
- Extract the fence checker into tasks/fences.py
- Promote task_modules, and say where the layering rules stop

### 📚 Documentation

- *(readme)* Add five badges and cut the prose back by a fifth
- Make the examples executable, and declare the layout opt-out
- Say why the four C-complexity blocks are shaped as they are
- Link the book and widen the package description
- *(ci)* Correct the comments the pre-commit config made stale
- *(design)* Introduce jointview, so the comments citing it have an antecedent
- *(build)* Fix the stale premise about how the opt-out reason spells its floor
- Give Config.__post_init__'s growth rule a ceiling
- Add a security policy
- Correct the --strict answer, which had gone stale twice
- Link upstream's decision records from the design page
- Add docs/paper/paper.tex describing the package
- Publish the compiled paper in the mkdocs book
- Correct drifted figures and split the three example gates
- Describe the toml and yaml fence checks in tasks.md
- Record why fences.py is the largest module in src/
- Make commit types release evidence, and flag the pending minor
- CLAUDE.md still said four entry points

### 🧪 Testing

- Assert exit-status and outcome contracts, not only argument vectors
- Assert the propagated exit code, not the collapsed one
- Cover the last 37 statements, without touching src
- Execute the 39 doctests, so the documented contracts are gated
- Cover the two defensive except branches, retiring their pragmas
- Assert the installed version matches the declared one
- Stub capture too, and assert the hermeticity guarantee

### ⚙️ Miscellaneous Tasks

- *(bumpversion)* Keep the README's `rhiza-task@` pin in step
- *(release)* Re-sync from rhiza v1.4.2, keeping the local trim
- Adopt rhiza's scorecard, codeql and quality-review stubs
- Test both ends of the declared dependency range
- Enforce ruff.toml in a gate CI runs
- Lift the book and paper workflows from rhiza
- Invoke the CLI end-to-end on every matrix leg, not just ubuntu
- SHA-pin the two reusable workflow calls
- Add CODEOWNERS and the branch and tag ruleset definitions
- Add an editorconfig
- Close the four gaps /quality found, and gate the complexity ceiling
- Drop the two upstream workflow delegations, and correct CLAUDE.md
- Install TeX Live on the ref the book deploys, fixing the paper 404
# Changelog

## [1.0.0] - 2026-08-20

### 🚀 Features

- *(shim)* Spell out the named tasks and declare them phony
- *(shim)* Name paper and presentation too
- *(shim)* Drop doctor from the named set
- *(shim)* List local.mk's own targets in `make help`
- *(shim)* Provision `uv` alongside `uvx`
- *(cli)* [**breaking**] Remove the Makefile shim

### 🚜 Refactor

- *(shim)* Name the goal the catch-all forwards
- *(shim)* Make FORCE the phony mechanism, drop the named list

### 📚 Documentation

- *(shim)* Cut the shim's comments back, and say what belongs in it

### ⚙️ Miscellaneous Tasks

- Untrack the root Makefile again

## [0.3.1] - 2026-08-19

### 🐛 Bug Fixes

- *(book)* Provision mkdocstrings, which the book bundle's own config requires

## [0.3.0] - 2026-08-19

### 🚀 Features

- *(tasks)* Tasks for the five bundles `.rhiza/make.d` could not retire (#22). One module
  per bundle — `github`, `docker`, `lfs`, `paper`, `presentation` — covering all eighteen
  targets under their original names, so `make view-prs` keeps working through the shim's
  catch-all. This reverses 0.1.0's "not ported: github.mk's seven `gh` wrappers (use `gh`
  directly)": `github` is in rhiza's `github-project` profile, so leaving it out kept the
  whole `.rhiza/make.d/` folder alive for the flagship profile.
- *(spec)* `Guard(tool=...)`, which is what `require-gh` and `require-marp` were — a target
  whose entire body is `command -v X >/dev/null || exit 1`, declared as a prerequisite of
  every helper. A missing tool is a **skip** carrying the install hint rather than the
  fragment's hard exit, because nothing in these five bundles is a gate; `--strict` gives
  the failure back to a caller who wants it.
- *(config)* `docker_folder`, `docker_image`, `paper_folder`, `presentation_file` and
  `marp_package`. `docker.mk`'s `DOCKER_FOLDER` was a `:=` — not configurable at all — and
  `PRESENTATION.md` was a literal.

### Deliberate differences from the fragments

Three, each recorded in its module docstring:

- **`lfs-install` configures the repository; it no longer downloads a binary.** lfs.mk's
  macOS branch queried the releases API, unzipped git-lfs into `.local/bin`, and ran
  `git-lfs install` — but `.local/bin` is not on PATH afterwards and every other target
  invokes the bare command, so `lfs-install` followed by `lfs-pull` still failed on a
  machine that had none. The `git lfs install` at the end is the part that worked and is
  what survives; the binary is now reported per platform, not fetched. Consumers who
  relied on the Linux `sudo apt-get` branch need one line of their own.
- **Marp comes from `npx --yes`, not `npm install -g`.** `require-marp` did not check for
  Marp, it installed it globally as a side effect of typing `make presentation`. `npx`
  keeps the convenience without mutating the machine; Marp on PATH still wins, and
  `marp_package` pins the spec.
- **`paper` no longer prefers `basanos.tex`** — one downstream repository's filename,
  hard-coded in a template every consumer syncs. Now `main.tex`, then `paper.tex`, then
  alphabetical, which is identical behaviour for a folder holding one `.tex`.

Dropped with the fragments: `require-gh`/`gh-install`, the same question spelled twice
because make cannot say it once; `require-marp`; and `FORGE_TYPE`, which github.mk computed
at parse time and no target ever read. The six gh templates are carried over byte-identical
— reproducing `timeago` and gh's colour handling in Python would be a worse table.

## [0.2.0] - 2026-08-18

### 🚀 Features

- *(tasks)* Add the Rust and Go language layers
- *(config)* Add rhiza.toml, and read the table from Cargo.toml too
- *(tasks)* Add coverage to all three layers

### 🐛 Bug Fixes

- *(config)* Split a string reaching a tuple field, and stop print eating markup
- *(config)* Let RHIZA_CHECKS name the rhiza_checks field
- *(shim)* Bootstrap uv when it is absent
- *(go)* Pass the coverage profile path with forward slashes

### 📚 Documentation

- *(changelog)* Note the Rust and Go layers

### 🎨 Styling

- *(config)* Restore the import order two merges shuffled

## [0.1.2] - 2026-08-18

### 🐛 Bug Fixes

- *(config)* Treat an empty setting as unset, and floor the CI OS matrix

## [0.1.1] - 2026-08-18

## [0.1.0] - unreleased

Initial extraction. Replaces `.rhiza/rhiza.mk` and `.rhiza/make.d/*.mk` (1023 synced
lines) with a pinned CLI, on the same principle as `pytest-rhiza` replacing
`.rhiza/tests`.

- `core` + `python-core` gate set: install, test, typecheck, security, deps, license,
  docs-coverage, fmt, semgrep, rhiza-test, todos, clean, doctor, all
- `tests` extras: benchmark, hypothesis-test, stress
- `book` / `marimo`: book, serve, marimo, marimo-validate
- Not ported: `github.mk`'s seven `gh` wrappers (use `gh` directly), `install-uv`
  (it cannot be a task, since it provisions the runtime every task runs under — the shim
  keeps it as a file target)

### Deliberate differences from the make layer

Four places where the port does not reproduce the recipe, each found by running the gates
against this package:

- **`security` passes `--ini .bandit` only when that file exists.** python.mk passes it
  unconditionally, and bandit treats a missing ini as a usage error — so a project without
  one got a red security gate reporting a configuration problem.
- **`doctor` treats GNU make as optional.** doctor.mk requires it, which was honest while
  the task layer *was* make. Only the shim needs it now.
- **The shim declares `local.mk: ;`.** An included makefile is a target make tries to remake
  first, and the catch-all routed that attempt to the CLI — so every invocation began with
  `unknown task: local.mk`.
- **`shim` writes to stdout, not through rich.** Console output word-wraps and expands
  tabs; a Makefile survives neither, so `rhiza-task shim > Makefile` produced a broken file.
