"""The fenced-example checker behind ``docs-examples``, and ``rhiza-test``'s look at the README.

Extracted from :mod:`rhiza_task.tasks.quality`, which had grown to 904 lines holding this
alongside seven unrelated task bodies -- and a module docstring describing only the latter.
Nothing here breached the complexity ceiling; the maintainability index falling 44.55 to
36.52 over the two changes that built this up was the signal, and cohesion was the actual
problem. See issue #113.

**Two names cross the boundary: :func:`check` and :func:`check_readme`.** That is deliberate and not merely tidy.
``CLAUDE.md``'s layering invariant forbids an underscore-prefixed name from crossing a
module boundary, so keeping the ``@task`` in ``quality.py`` while moving the helpers here
would have meant making seven private functions public -- turning an internal decomposition
into an API. An entry point for each gate, taking its whole body, instead leaves the helpers
private, where they belong.

What the gate is *for* stays on the task in ``quality.py``, because that is where a reader
looking for a gate looks. What it *does* is here.

**This module is the largest in ``src/`` -- roughly 900 lines since ``result`` left, with a
maintainability index in the low 30s at the time of writing -- and that is accepted.** Worth
stating outright, because the index is *lower* than the 36.52 that got the checker extracted from
``quality.py`` in the first place, so the numbers alone read as having made things worse.
They did not, and the reason is the one #113 was actually about: ``quality.py`` was 904 lines
doing **two** jobs with a docstring describing one of them, and this is one job. Radon's
maintainability index falls with size and Halstead volume whether or not a module is
coherent, so it cannot tell those apart -- which is why cohesion, not the index, was the
argument then and is the argument now.

The figures are written loosely and dated on purpose, following ``pyproject.toml``'s note on
the coverage floor: they move with every commit, they are incidental to the argument, and a
comment stating one exactly is a comment the next edit falsifies. This paragraph proved it --
adding it grew the file and dropped the index, so the precise numbers it first carried were
wrong by the time it was saved. ``uvx radon mi src -s`` prints the current figure. What does
not move: nothing here exceeds B (10), the average across ``src/`` is A, and about a
seventh of these lines are comments, which is this repository's house style rather than
padding.

The condition that changes the answer is **a second job arriving, not a line count**. If
something lands here that is not fenced-example checking, split on that seam. Splitting on
size alone is the move to resist: the obvious cut -- the parser (``Fence``, :func:`_fences`,
the language constants) away from the five checkers -- would put a type in one module and
its only five consumers in another, which is worse than a long file. ``pycon`` arriving did
not change that answer: doctesting a transcript is fenced-example checking, the same job.

**Accumulation is the other ceiling, and it is what retired ``result``.** ``ci.yml`` caps
how many blocks at CC >= 6 one module may hold, and ``pycon`` brought this one to that cap.
A decomposition was weighed and not taken: every cut needs ``Fence`` on both sides, which
means either the parser split the paragraph above resists or an import cycle, so the
cheaper way under the cap was to stop carrying the superseded form. See #196.

Five kinds of fence are checked and the rest are counted:

* ``pycon`` -- **the convention for a runnable example**: a doctest transcript, ``>>>`` and
  ``...`` prompts with the expected output inline. Every pycon fence in one file is joined,
  in document order, into a single doctest with one shared namespace and ``ELLIPSIS``, and
  run in the project environment -- so a stale output is reported at the file and line of
  the example that printed it. A fence flagged ``+RHIZA_SKIP`` in its info string is left
  out and counted as unchecked. The flag does the same for every other kind.
* ``python`` -- :func:`compile`, so a fence that is a *fragment* still passes. Names need not
  resolve; only the syntax is asserted.
* ``bash``/``sh``/``shell`` -- ``bash -n``, which parses without executing. Never executed, because a
  README's shell is routinely ``rm -rf`` and ``git push``, and an unparseable fence is a
  documentation bug without running it.
* ``toml`` -- :func:`tomllib.loads`, in this process. Stdlib at this package's Python floor,
  so it needs nothing provisioned and is checked on every machine that can run the gate.
* ``yaml``/``yml`` -- a real parser, provisioned into a subprocess because adding one to this
  package's runtime dependencies to serve two fences would be the wrong trade: it is a
  published CLI whose install cost every consumer pays on every ``uvx`` invocation.

Anything else -- ``mermaid``, ``makefile``, fences carrying no language at all, and the
retired ``result`` block, once diffed against the python fences above it and superseded by
``pycon`` -- is reported as unchecked with a count. Naming the count is the point: silence
there would read as "everything was checked", and for ``result`` in particular it would hide
that a block the gate used to diff no longer is.

Two of the five can go unavailable on a machine that runs the gate fine otherwise, and both
follow the rule the tool guards elsewhere in this package follow -- the fences are counted
out of the checked total and named on their own line, never assumed sound. ``bash`` may be
absent, and the yaml parser has to be fetched.

Parsing is *not* validation, and the distinction is worth keeping: a ``toml`` fence that
parses may still name a setting this package does not have, and a ``yaml`` fence that parses
may still be an invalid workflow. Schema-checking either would need the schema, and for the
workflow snippets arbitre already owns that question over the real files. What this closes
is the narrower gap where a fence stopped being the language it claims.
"""

from __future__ import annotations

import json
import re
import shutil

# The `bash -n` probe below is a fixed argument vector, with no shell -- which is what bandit's
# B404 asks about. The reason sits here rather than on the suppression comment itself: bandit
# reads everything after that marker as a comma-separated list of test IDs, so a trailing
# explanation becomes one `Test in comment:` warning per word.
import subprocess  # nosec B404
import textwrap
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..config import Config
from ..spec import Failed, Skip
from ..uv import not_started, uv_run


@dataclass(frozen=True)
class Scan:
    """One pass over the documentation, before any checking.

    A record for the reason :class:`Tally` is one: :func:`check` reached C (12) once README
    joined the sources, which would have made it the third C-ranked block in this package.
    ``CLAUDE.md`` asks for an argument per C block and this one had none worth making --
    parsing, checking and reporting are three jobs, and splitting them is the decomposition
    the metric was pointing at rather than a contortion to satisfy it. Passing the four
    results positionally between those parts is what a record avoids.

    Attributes:
        per_file: The docs tree's fences, grouped by file, because a file's pycon fences share
            one doctest namespace *in that file* and nowhere else.
        fences: The same fences, flat. The docs tree only -- the code checkers' subject.
        readme: ``README.md``'s data fences, and none of its code fences. Empty when there is
            no README. See :func:`_readme_fences`.
        bash: Absolute path to bash, or None when it is absent -- resolved once, because its
            absence must leave the shell fences counted rather than fail the gate.
    """

    per_file: list[list[Fence]]
    fences: list[Fence]
    readme: list[Fence]
    bash: str | None

    @property
    def data(self) -> list[Fence]:
        """Return the fences the data checkers see: the docs tree's and README's together.

        One list rather than a second pass over README, because :func:`_yaml_violations` owns a
        single scratch folder -- calling it twice would have the second run clobber the first's
        markers -- and one subprocess for every yaml fence is cheaper anyway.

        Returns:
            Every fence from both sources.
        """
        return self.fences + self.readme


def check(cfg: Config) -> None:
    """Run the gate: parse every checkable fence, doctest the pycon ones, print the inventory.

    The body of the ``docs-examples`` task. The task
    itself is registered in :mod:`rhiza_task.tasks.quality` and carries the argument for why
    the gate exists.

    Three steps, each its own function: :func:`_scan` parses, this gathers the violations, and
    :func:`_verdict` prints and decides. See :class:`Scan` for why that split exists.

    Args:
        cfg: The resolved config.

    Raises:
        Skip: When nothing was measured. Documentation carrying nothing runnable would
            otherwise score a silent pass, which is the failure this gate exists to make
            visible.
        Failed: When at least one example is broken or stale.
    """
    scratch = cfg.root / "_tests" / "docs-examples"
    scratch.mkdir(parents=True, exist_ok=True)
    scan = _scan(cfg)

    # None, not [], when the parser could not be provisioned: an empty list is
    # "checked, all sound", and reporting a machine's missing network as a clean bill of
    # health is the one thing this gate must never do. `bash` is handled the same way, in
    # `_scan`, by the same argument.
    yaml_broken = _yaml_violations(scan.data, cfg, scratch)

    broken = [
        *_unclosed_violations(scan.data),
        *_toml_violations(scan.data),
        *(yaml_broken or []),
        *_code_violations(scan.per_file, scan.bash, cfg, scratch),
    ]
    _verdict(cfg, scan, broken, yaml_broken is not None)


def check_readme(cfg: Config) -> None:
    """Check that there is a ``README.md``, and that its code examples hold.

    Part of ``rhiza-test``, which every repository runs, and not of ``docs-examples``, which is
    opt-in and skips without a docs folder. pytest-rhiza did this with a parser of its own, until
    the two were the same job done twice. The data fences stay with :func:`check`.

    Args:
        cfg: The resolved config.

    Raises:
        Failed: When there is no README, it is empty, or an example in it is broken or stale.
    """
    fences = _readme_code(cfg)
    scratch = cfg.root / "_tests" / "readme-examples"
    scratch.mkdir(parents=True, exist_ok=True)
    bash = _working_bash(scratch) if _tally(fences).shell else None
    broken = _code_violations([fences], bash, cfg, scratch)
    for violation in broken:
        print(violation)
    _report(fences, bash, True, 1)
    if broken:
        raise Failed(1, f"{len(broken)} broken example(s) in README.md")


def _readme_code(cfg: Config) -> list[Fence]:
    """Return every fence of ``README.md`` but the data fences, which :func:`_readme_fences` has.

    Args:
        cfg: The resolved config.

    Returns:
        The fences, in document order.

    Raises:
        Failed: When there is no README, or it is empty.
    """
    readme = cfg.root / "README.md"
    text = readme.read_text(encoding="utf-8", errors="replace") if readme.is_file() else ""
    if not text.strip():
        raise Failed(1, "README.md is missing or empty")
    return [fence for fence in _fences("README.md", text) if fence.language not in DATA_FENCE_LANGUAGES]


def _working_bash(scratch: Path) -> str | None:
    """Return a bash that can parse, or None.

    On Windows the first one on the PATH may be the WSL launcher, which fails on any script when
    no distribution is installed. ``rhiza-test`` would then report every fence as broken.

    Args:
        scratch: Directory for the throwaway script.

    Returns:
        Its path, or None when there is none or it rejects a script that does nothing.
    """
    bash = shutil.which("bash")
    return bash if bash and _shell_problem(":\n", bash, scratch / "fence.sh") is None else None


def _code_violations(per_file: list[list[Fence]], bash: str | None, cfg: Config, scratch: Path) -> list[str]:
    """Return what is wrong with the python, shell and pycon fences of some files.

    Args:
        per_file: Fences grouped by file.
        bash: Absolute path to bash, or None to leave the shell fences unchecked.
        cfg: The resolved config.
        scratch: Directory for the throwaway files.

    Returns:
        Violation messages, one per broken fence or example.
    """
    fences = [fence for one_file in per_file for fence in one_file if not fence.skip]
    return [
        *_syntax_violations(fences),
        *(_shell_violations(fences, bash, scratch) if bash else []),
        *_pycon_violations(per_file, cfg, scratch),
    ]


def _scan(cfg: Config) -> Scan:
    """Parse every markdown file this gate looks at, and resolve bash once.

    Args:
        cfg: The resolved config.

    Returns:
        What was found, as a :class:`Scan`.
    """
    per_file = [
        _fences(md.relative_to(cfg.root).as_posix(), md.read_text(encoding="utf-8", errors="replace"))
        for md in sorted(cfg.path("docs_folder").rglob("*.md"))
    ]
    return Scan(
        per_file=per_file,
        fences=[fence for one_file in per_file for fence in one_file],
        readme=_readme_fences(cfg),
        # Resolved once: `bash` is absent on a stock Windows runner, and its absence must leave
        # the shell fences *unchecked and counted* rather than failing the gate for a fact
        # about the machine. Same reasoning as `Guard(tool=...)` raising Skip rather than
        # Failed.
        bash=shutil.which("bash"),
    )


def _verdict(cfg: Config, scan: Scan, broken: list[str], yaml_ran: bool) -> None:
    """Print the violations and the inventory, then raise the outcome.

    Args:
        cfg: The resolved config.
        scan: What :func:`_scan` found.
        broken: Every violation message, in the order they were gathered.
        yaml_ran: Whether the yaml parser could be provisioned.

    Raises:
        Skip: When nothing was measured, so a pass would mean nothing.
        Failed: When at least one example is broken or stale.
    """
    for violation in broken:
        print(violation)

    measured = _report(scan.fences, scan.bash, yaml_ran, len(scan.per_file))
    if scan.readme:
        # Its own line, and outside the inventory above, because README contributes only its
        # data fences: folding two of its ten into "12 file(s), 64 fence(s)" would read as
        # full coverage of a file this gate deliberately only half-looks at.
        print(f"[INFO] README.md: {len(scan.readme)} data fence(s) checked; its code fences are rhiza-test's")
    # `broken` is asked first: a fence in a language nobody checks can still be left open.
    if not broken and not measured and not scan.readme:
        raise Skip(f"no checkable fence under {cfg.docs_folder}")
    if broken:
        # `and README.md` rather than only the docs folder: since data fences are checked in
        # both, a summary naming one scope would point a reader at the wrong file for half the
        # failures it reports. The per-violation lines above carry the real locations.
        scope = f"{cfg.docs_folder} and README.md" if scan.readme else cfg.docs_folder
        raise Failed(1, f"{len(broken)} broken example(s) under {scope}")


# Deliberately permissive about what follows the language: mkdocs-material accepts
# ```python title="x", and an opening fence this pattern failed to match would have its
# *closing* fence read as the next opening one, cascading the misparse through the rest of
# the file. Matching any fence line and keeping only the first word cannot do that.
#
# The one line that looks like a fence and is not has a backtick after the marker, as
# ```pip install x``` does: that is a code span, and reading it as a fence swallowed the next
# real one (#384). Tildes have no such rule. A bare marker both opens and closes, which is why
# :func:`_fences` tracks state instead of classifying lines independently.
#
# Block quotes and list markers may come first, as in ``1. ```bash``. Missing those took the
# closing line for an opening one, which hid the next real fence or failed a sound page (#410).
DOC_FENCE_OPEN = re.compile(
    r"^(?P<containers>(?:[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])(?=[ \t])))*)"
    r"[ \t]*(?P<marker>`{3,}(?=[^`]*$)|~{3,})[ \t]*(?P<language>\S*)(?P<flags>.*)"
)

# `console` and `shell-session` are excluded on purpose: their content
# is a transcript -- prompts, output and all -- so `bash -n` would reject the very thing that
# makes them correct. A language this set does not name is counted as unchecked and reported
# rather than guessed at.
SHELL_FENCE_LANGUAGES = frozenset({"bash", "sh", "shell"})

# A line that starts with one of these is drawn, not typed: the fence is a directory tree.
# Anchored, because a command may print such a character.
TREE_LINE = re.compile(r"^[ \t]*(?:├──|└──|│)", re.MULTILINE)

PYTHON_FENCE_LANGUAGE = "python"

# The convention for a runnable example across the fleet: a standard doctest transcript.
PYCON_FENCE_LANGUAGE = "pycon"

# The info-string flag that takes one fence out of every check but the one for its closing line.
SKIP_FLAG = "+RHIZA_SKIP"

# `tomllib` is stdlib at the floor this package declares (`requires-python = ">=3.11"`), so
# the toml half costs nothing to provision -- and it is the half that matters most here: the
# toml fences under `docs/` are this package's own `[tool.rhiza-task]` and `[tool.bumpversion]`
# examples, which is precisely the class that goes stale when a setting is renamed or a
# default moves. Eleven of them at the time of writing, against two yaml.
TOML_FENCE_LANGUAGE = "toml"

# `yml` as well as `yaml`: mkdocs-material's own docs spell it both ways, and a fence this set
# failed to name would be silently counted as unchecked rather than parsed -- the exact
# silence this gate exists to break.
YAML_FENCE_LANGUAGES = frozenset({"yaml", "yml"})

# The driver :func:`_yaml_violations` writes out and runs. A module-level constant with its
# body at column 0, rather than an indented literal inside that function, and the indentation
# is the whole point: `CLAUDE.md` documents
# `grep -rnE '^\s+(from|import) ' src/` as the way to check this package for deferred imports,
# and tells the reader it returns two lines. An indented `import yaml` inside a string literal
# matched that pattern and took it to four -- two false positives in the one check the
# layering invariant is verified by, which is worse than the invariant being unchecked because
# it teaches the reader to ignore the output. At column 0 nothing matches and the documented
# count holds.
#
# `started.txt` is written before any parsing and `report.txt` after all of it, so the caller
# can tell three outcomes apart that would otherwise collapse into one: the parser could not
# be provisioned (no marker at all), the checker ran and crashed (marker, no report), and the
# checker finished (both). Without the first marker a bug in this script is indistinguishable
# from a machine with no network, and the gate passes green either way.
YAML_CHECKER_SCRIPT = """\
import pathlib

import yaml

here = pathlib.Path(__file__).parent / "yaml"
(here / "started.txt").write_text("ok", encoding="utf-8")
broken = []
for number, where in enumerate((here / "index.txt").read_text(encoding="utf-8").splitlines()):
    try:
        yaml.safe_load((here / f"{number:04d}.yaml").read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        # Flattened: a YAMLError's str spans four lines with a caret diagram, and the
        # report this joins is one line per violation.
        detail = " ".join(str(exc).split())
        broken.append(f"{where}: yaml fence does not parse: {detail}")
(here / "report.txt").write_text("\\n".join(broken), encoding="utf-8")
"""

# The languages `docs-examples` checks in ``README.md`` as well as under the docs folder (#112).
# README's code fences belong to `rhiza-test`, which every repository runs: see
# :func:`check_readme`. Dividing by language keeps one verdict per fact.
DATA_FENCE_LANGUAGES = YAML_FENCE_LANGUAGES | {TOML_FENCE_LANGUAGE}
CHECKED_FENCE_LANGUAGES = (
    SHELL_FENCE_LANGUAGES | YAML_FENCE_LANGUAGES | {PYCON_FENCE_LANGUAGE, PYTHON_FENCE_LANGUAGE, TOML_FENCE_LANGUAGE}
)

# The driver :func:`_pycon_violations` writes out and runs, at column 0 for the reason
# `YAML_CHECKER_SCRIPT` is: an indented import inside a string literal is a false positive in
# the grep `CLAUDE.md` documents for deferred imports.
#
# `doctest` is stdlib, so unlike the yaml driver this provisions nothing extra; it runs in the
# *project* environment, because the examples import the package. The
# runner's two reporting hooks are overridden to collect one message per failing example in
# place of doctest's own report, and the fence's opening line is added to each example's
# offset so the message points at the file line a reader edits. The report is JSON rather
# than one line per violation because a stale-output message spans three lines.
#
# `DocTestParser` raises ValueError on a malformed prompt -- `>>>x`, or a continuation line
# indented differently from its `>>>` -- and that fence is reported and left out, while the
# rest of the file still runs.
PYCON_CHECKER_SCRIPT = """\
import doctest
import json
import pathlib

here = pathlib.Path(__file__).parent / "pycon"
broken = []


class Collector(doctest.DocTestRunner):
    def report_failure(self, out, test, example, got):
        broken.append(
            f"{test.filename}:{example.lineno + 1}: pycon output is stale\\n"
            f"           expected: {example.want.strip()!r}\\n"
            f"           actual:   {got.strip()!r}"
        )

    def report_unexpected_exception(self, out, test, example, exc_info):
        kind, value = exc_info[0].__name__, exc_info[1]
        broken.append(f"{test.filename}:{example.lineno + 1}: pycon example raised {kind}: {value}")


parser = doctest.DocTestParser()
runner = Collector(optionflags=doctest.ELLIPSIS)
for document in json.loads((here / "input.json").read_text(encoding="utf-8")):
    path, examples = document["path"], []
    for line, code in document["fences"]:
        try:
            found = parser.get_examples(code, name=f"{path}:{line}")
        except ValueError as exc:
            broken.append(f"{path}:{line}: pycon fence is malformed: {exc}")
            continue
        for example in found:
            # 0-based within the body, and body line 0 is the line after the opening fence.
            example.lineno += line
        examples.extend(found)
    test = doctest.DocTest(examples, {"__name__": "__main__"}, path, path, 0, None)
    runner.run(test, out=lambda _text: None)
(here / "report.json").write_text(json.dumps(broken), encoding="utf-8")
"""


@dataclass(frozen=True)
class Fence:
    """One fenced code block, located and dedented.

    Attributes:
        path: Repository-relative path, posix-separated, because this reaches report output
            a reader pastes into an editor.
        line: 1-based line number of the opening fence.
        language: The info string's first word, lowercased; empty when the fence carries none.
        code: The block's content, dedented.
        skip: Whether the info string carries :data:`SKIP_FLAG`. Defaulted so a fence built by
            hand is an ordinary one.
        closed: Whether a closing marker, or the end of its block quote, ended it.
    """

    path: str
    line: int
    language: str
    code: str
    skip: bool = False
    closed: bool = True


@dataclass(frozen=True)
class Tally:
    """How many fences of each kind the tree holds.

    A record rather than the tuple this used to be. Four counts unpacked positionally were
    already at the edge of readable; toml and yaml take it to six, where
    ``pycon, python, shell, toml, yaml, unchecked = _tally(fences)`` stops being checkable by
    eye and a transposed pair would report shell fences as toml with nothing failing. The
    fields carry the meaning instead.

    Attributes:
        pycon: ``pycon`` fences not flagged ``+RHIZA_SKIP``, doctested per file.
        python: ``python`` fences, checked by :func:`compile`.
        shell: ``bash``/``sh``/``shell`` fences, checked by ``bash -n`` when bash is present.
        toml: ``toml`` fences, checked in-process by :mod:`tomllib`.
        yaml: ``yaml``/``yml`` fences, checked by a provisioned parser in a subprocess.
        unchecked: Each remaining language paired with its count, commonest first and then
            alphabetically so the report line is diffable between runs. A fence with no
            language at all is counted under ``(none)``, and a skipped one under its language and
            the flag, such as ``pycon +RHIZA_SKIP`` -- named, because a skip is a fence nothing ran.
    """

    pycon: int
    python: int
    shell: int
    toml: int
    yaml: int
    unchecked: list[tuple[str, int]]


def _fences(path: str, text: str) -> list[Fence]:
    """Return every fenced code block in one markdown file, in document order.

    Indentation is why this is a state machine rather than a regex over the whole file:
    mkdocs admonitions and content tabs indent their fences by four spaces, and ``faq.md``
    indents one by three inside a numbered list. ``textwrap.dedent`` on the collected body is
    what makes those compile -- without it every fence inside an admonition is an
    ``IndentationError``, which would be a finding against this checker rather than the docs.

    A fence inside another is content, not an example of its own. The outer one has the longer
    marker, or the other character, and only its own kind closes it: see :func:`_closes`.

    A fence still open at the end of the file is returned too, marked as such. It was dropped
    once, so a broken example in it was neither checked nor counted (#402).

    Args:
        path: Repository-relative path, stored on each returned fence.
        text: The file's content.

    Returns:
        The fences found, dedented.
    """
    fences: list[Fence] = []
    opening: re.Match[str] | None = None
    start = 0
    body: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        content = _content(line, opening)
        if content is None:
            fences += _still_open(path, start, opening, body)
            opening, start, body = DOC_FENCE_OPEN.match(line), number, []
        elif opening is not None and _closes(content, opening["marker"]):
            fences.append(_fence(path, start, opening, body))
            opening = None
        else:
            body.append(content)
    return fences + _still_open(path, start, opening, body)


def _content(line: str, opening: re.Match[str] | None) -> str | None:
    """Return a line of the open fence without the block quote markers in front of it.

    Args:
        line: The line.
        opening: The match that opened the fence, or None when none is open.

    Returns:
        The content, or None when the line is in no fence: none is open, or its quote has ended.
    """
    if opening is None:
        return None
    quote = re.match(rf"(?:[ \t]*>[ \t]?){{{opening['containers'].count('>')}}}", line)
    return line[quote.end() :] if quote else None


def _still_open(path: str, line: int, opening: re.Match[str] | None, body: list[str]) -> list[Fence]:
    """Return the fence that has not met its closing marker, if there is one.

    In a block quote that is sound markdown: the fence ends with the quote, and what follows
    is shown as text. Anywhere else it is an error, see :func:`_unclosed_violations`.

    Args:
        path: Repository-relative path.
        line: The opening line's number.
        opening: The match that opened the fence, or None when none is open.
        body: The lines after it.

    Returns:
        That fence, or nothing.
    """
    return [_fence(path, line, opening, body, closed=">" in opening["containers"])] if opening else []


def _fence(path: str, line: int, opening: re.Match[str], body: list[str], closed: bool = True) -> Fence:
    """Build a fence from its opening line and its content.

    Args:
        path: Repository-relative path.
        line: The opening line's number.
        opening: What :data:`DOC_FENCE_OPEN` matched there.
        body: The lines after it.
        closed: Whether something ended it.

    Returns:
        The fence, dedented.
    """
    return Fence(
        path,
        line,
        language=opening["language"].lower(),
        code=textwrap.dedent("\n".join(body)),
        skip=SKIP_FLAG in opening["flags"].split(),
        closed=closed,
    )


def _unclosed_violations(fences: list[Fence]) -> list[str]:
    """Return one message per fence that is never closed, whatever its language.

    Everything after it is shown as code, so the page is broken even where the content parses.

    Args:
        fences: The fences to check.

    Returns:
        The messages, naming the line that opens the fence.
    """
    return [f"{fence.path}:{fence.line}: fence is never closed" for fence in fences if not fence.closed]


def _closes(line: str, marker: str) -> bool:
    """Say whether a line ends the fence that ``marker`` opened.

    Args:
        line: A line inside the fence.
        marker: The backticks or tildes of the opening line.

    Returns:
        True when the line holds nothing but the same character, at least as many times.
    """
    text = line.strip()
    return len(text) >= len(marker) and set(text) == {marker[0]}


def _readme_fences(cfg: Config) -> list[Fence]:
    """Return ``README.md``'s data fences, and none of its code fences.

    The filter is the whole function. :func:`check_readme` checks the others under
    ``rhiza-test``, and two gates should not report one fact.

    Absent rather than required: a repository need not have a README, and this gate's subject
    is the docs tree.

    Args:
        cfg: The resolved config.

    Returns:
        The toml and yaml fences in ``README.md``, or an empty list when there is no README.
    """
    readme = cfg.root / "README.md"
    if not readme.is_file():
        return []
    found = _fences("README.md", readme.read_text(encoding="utf-8", errors="replace"))
    return [fence for fence in found if fence.language in DATA_FENCE_LANGUAGES and not fence.skip]


def _syntax_violations(fences: list[Fence]) -> list[str]:
    """Return one message per python fence that does not parse.

    :func:`compile` rather than execution, so a fence holding a *fragment* -- ``guards =
    (Guard("source_folder"),)`` in ``adding_a_task.md``, with ``Guard`` never imported --
    passes. Undefined names are not the question; syntax is.

    Args:
        fences: Every fence in the tree.

    Returns:
        Violation messages, one per broken fence.
    """
    broken: list[str] = []
    for fence in fences:
        if fence.language != PYTHON_FENCE_LANGUAGE:
            continue
        try:
            compile(fence.code, f"{fence.path}:{fence.line}", "exec")
        except SyntaxError as exc:
            # The *offending* line, not the fence's: `getting_started.md` holds 24 fences, and
            # "somewhere in this file" is the part of a report a reader has to redo by hand.
            # `fence.line` is the opening backticks, so body line 1 sits one below it, which is
            # what makes this sum the absolute line rather than one short of it.
            broken.append(f"{fence.path}:{fence.line + (exc.lineno or 0)}: python fence does not parse: {exc.msg}")
    return broken


def _shell_violations(fences: list[Fence], bash: str, scratch: Path) -> list[str]:
    """Return one message per shell fence that does not parse.

    ``-n`` is the whole point: bash reads and parses the script and exits without running a
    command of it. So this validates ``rm -rf`` and ``git push`` fences without their
    consequences.

    Captured rather than streamed through :func:`~rhiza_task.uv.tool`, which every other
    binary in this package goes through, for two reasons that both come from this being a
    checker rather than a gate over one command: the message is wanted *per fence* and lives
    on stderr, and echoing ``$ bash -n ...`` once per fence would bury the report it exists to
    produce under twenty invocation lines. ``_git`` above captures for the same reason.

    Args:
        fences: Every fence in the tree.
        bash: Absolute path to bash, already resolved by the caller.
        scratch: Directory for the throwaway script.

    Returns:
        Violation messages, one per broken fence.
    """
    script = scratch / "fence.sh"
    broken: list[str] = []
    for fence in filter(_is_script, fences):
        if why := _shell_problem(fence.code, bash, script):
            broken.append(f"{fence.path}:{fence.line}: shell fence does not parse: {why}")
    return broken


def _is_script(fence: Fence) -> bool:
    """Return whether a fence is shell to be parsed, and not a directory tree labelled as shell."""
    return fence.language in SHELL_FENCE_LANGUAGES and not TREE_LINE.search(fence.code)


def _shell_problem(code: str, bash: str, script: Path) -> str | None:
    """Ask ``bash -n`` whether one fence parses.

    Args:
        code: The fence's content.
        bash: Absolute path to bash.
        script: The throwaway file to put it in.

    Returns:
        What bash says is wrong, or None when it parses.

    Raises:
        Failed: When bash cannot be started.
    """
    script.write_text(code, encoding="utf-8")
    try:
        checked = subprocess.run(  # noqa: S603  # nosec B603
            [bash, "-n", str(script)],
            capture_output=True,
            # Not the locale's encoding: bash quotes the broken line, whatever is in it (#412).
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise not_started(bash, exc) from exc
    if not checked.returncode:
        return None
    # bash reports against the throwaway path and its own line numbers, neither of which the
    # reader can act on. The fence's own location is what the caller puts in front, so the
    # script path is stripped to leave the diagnosis.
    detail = checked.stderr.strip().splitlines()
    return detail[-1].replace(str(script), "fence") if detail else f"exit {checked.returncode}"


def _toml_violations(fences: list[Fence]) -> list[str]:
    """Return one message per toml fence that does not parse.

    In this process and with no subprocess, unlike every other checker here, because
    :mod:`tomllib` is stdlib from 3.11 and this package declares ``requires-python = ">=3.11"``.
    So there is nothing to provision and nothing to skip for: a toml fence is checked on every
    machine that can run the gate at all, which is not true of the shell or yaml halves.

    A *fragment* is accepted the way :func:`_syntax_violations` accepts one -- ``tomllib``
    parses a bare ``key = value`` with no table header perfectly well, which is what most
    configuration examples in ``docs/`` are. Only genuine syntax errors are reported.

    Args:
        fences: Every fence in the tree.

    Returns:
        Violation messages, one per broken fence.
    """
    broken: list[str] = []
    for fence in fences:
        if fence.language != TOML_FENCE_LANGUAGE or fence.skip:
            continue
        try:
            tomllib.loads(fence.code)
        except tomllib.TOMLDecodeError as exc:
            # `exc` already carries "(at line N, column M)", and that N is relative to the
            # fence body. Prefixing the fence's own line would produce two numbers meaning
            # different things on one line, so the message is taken whole and the fence is
            # located by its opening line alone -- the same choice `_shell_violations` makes.
            broken.append(f"{fence.path}:{fence.line}: toml fence does not parse: {exc}")
    return broken


def _yaml_violations(fences: list[Fence], cfg: Config, scratch: Path) -> list[str] | None:
    """Return one message per yaml fence that does not parse, or None when unmeasured.

    The one checker here that needs a package this project does not depend on. That is the
    whole reason it is a subprocess: ``rhiza-task`` is a published CLI, so every runtime
    dependency is an install cost paid by every consumer on every ``uvx`` invocation, and
    taking one on to parse two fences in this repository's own docs would be a poor trade.
    ``uv_run(..., withs=("pyyaml",), no_project=True)`` provisions it for the length of one
    call instead -- the same move :func:`~rhiza_task.tasks.book.marimo` makes for marimo, and
    the reason :mod:`rhiza_task.uv` grew ``withs`` at all.

    The fences are written to files rather than embedded in the generated script. Embedding
    would need them escaped into a literal, and a yaml fence is exactly the kind of text --
    quotes, backslashes, indentation that carries meaning -- where an escaping bug would look
    like a parse failure in the document. Files move the bytes without reinterpreting them.

    Three outcomes, deliberately distinguished by two marker files rather than by an exit
    status. ``uv`` exits non-zero both when it cannot resolve ``pyyaml`` and when the script it
    provisioned crashes, so the status alone cannot separate a machine's missing network from
    this repository's bug -- and collapsing them is the worse error, because "unavailable" is a
    pass. ``started.txt`` is written immediately after ``import yaml`` and ``report.txt`` after
    the last fence, so their presence answers it: neither means the parser never arrived, the
    first alone means the checker died mid-run, and both mean it finished.

    Args:
        fences: Every fence in the tree.
        cfg: The resolved config.
        scratch: Directory for the throwaway files.

    Returns:
        Violation messages, one per broken fence; an empty list when the tree holds no yaml
        fence or every one of them parsed; a single-item list naming the script when it started
        and did not finish, which fails the gate; or None when the parser could not be
        provisioned at all, so the caller can report the fences as unchecked rather than sound.
    """
    targets = [fence for fence in fences if fence.language in YAML_FENCE_LANGUAGES and not fence.skip]
    if not targets:
        return []

    folder = scratch / "yaml"
    folder.mkdir(parents=True, exist_ok=True)
    for number, fence in enumerate(targets):
        (folder / f"{number:04d}.yaml").write_text(fence.code, encoding="utf-8")
    (folder / "index.txt").write_text("\n".join(f"{fence.path}:{fence.line}" for fence in targets), encoding="utf-8")

    started = folder / "started.txt"
    report = folder / "report.txt"
    # Unlinked first: each file's *existence* is a verdict, so a stale copy from a previous
    # invocation would report last run's outcome as this one's.
    started.unlink(missing_ok=True)
    report.unlink(missing_ok=True)
    script = scratch / "fence_yaml.py"
    script.write_text(YAML_CHECKER_SCRIPT, encoding="utf-8")

    code = uv_run(
        "python",
        script.relative_to(cfg.root).as_posix(),
        cwd=cfg.root,
        withs=("pyyaml",),
        no_project=True,
        check=False,
    )
    if not started.is_file():
        # Never reached the first statement after `import yaml`: no network, no such package,
        # no interpreter. A fact about the machine, so the caller counts these fences as
        # unchecked rather than failing the gate.
        return None
    if not report.is_file():
        # Started and did not finish, which is this repository's bug and not the machine's --
        # so it is a violation, and the gate goes red. Before `started.txt` existed this case
        # returned None and read as "parser unavailable", meaning a broken checker reported
        # itself as a clean skip.
        return [f"{script.name}: the yaml checker started and did not finish (exit {code})"]
    # An empty report file is "ran, found nothing", which splitlines turns into [] -- distinct
    # from the None above, and the distinction is the point of writing the files at all.
    return report.read_text(encoding="utf-8", errors="replace").splitlines()


def _pycon_violations(per_file: list[list[Fence]], cfg: Config, scratch: Path) -> list[str]:
    """Return one message per pycon example whose output is stale, raised, or malformed.

    **The check the fleet's convention rests on.** A pycon fence is a doctest transcript, so
    the expected output sits beside the statement that prints it, and the file and line a
    stale example is reported at are the example's own -- where the retired ``result`` block
    could only name itself and leave the reader to find which print moved.

    Per file, and every non-skipped pycon fence of that file joined in document order into
    *one* doctest, so a name bound in the first fence is in scope in the next: a page that
    defines a task and then looks it up is one example split across prose, which is exactly
    how ``adding_a_task.md`` reads. Files never share a namespace: a page's examples are
    read on that page, and a name leaking in from another would pass an example no reader
    could reproduce.

    ``ELLIPSIS`` is on, so ``...`` in an expected output matches anything -- a path, an
    address, a timing. That is the one loosening, and it is opt-in *per example*: an output
    that does not write ``...`` is compared exactly.

    A subprocess through :func:`~rhiza_task.uv.uv_run`, in the project environment, and not
    :func:`exec` in this process, which would be shorter: the examples in
    ``adding_a_task.md`` call ``@task``, which registers into the live
    :data:`~rhiza_task.spec.REGISTRY`, so running them here would add a task to the process
    running the gate and a later ``list`` in the same ``rhiza-task all`` would print one that
    does not exist. Isolation is a requirement, not caution. Always executed, no opt-in, and a
    run that did not finish is a violation rather than a skip, because an unrunnable example
    documents nothing. The fences reach the driver as JSON in a file, for the reason
    :func:`_yaml_violations` writes files: no escaping to get wrong.

    Args:
        per_file: Fences grouped by file, so a namespace cannot reach across files.
        cfg: The resolved config.
        scratch: Directory for the driver, its input and its report.

    Returns:
        Violation messages, one per failing example or malformed fence; an empty list when the
        tree holds no runnable pycon fence or every example matched; or a single message
        naming the driver when it did not write its report, which fails the gate.
    """
    documents = [document for one_file in per_file if (document := _pycon_document(one_file))]
    if not documents:
        return []

    folder = scratch / "pycon"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "input.json").write_text(json.dumps(documents), encoding="utf-8")
    report = folder / "report.json"
    # Unlinked first, as the yaml markers are: a report left by the last run would be read as
    # this one's verdict.
    report.unlink(missing_ok=True)
    script = scratch / "pycon_fences.py"
    script.write_text(PYCON_CHECKER_SCRIPT, encoding="utf-8")

    code = uv_run("python", script.relative_to(cfg.root).as_posix(), cwd=cfg.root, check=False)
    if not report.is_file():
        return [f"{script.name}: the pycon checker did not finish (exit {code})"]
    return [str(message) for message in json.loads(report.read_text(encoding="utf-8", errors="replace"))]


def _pycon_document(one_file: list[Fence]) -> dict[str, object] | None:
    """Return one file's runnable pycon fences as the driver reads them, or None if it has none.

    Split out of :func:`_pycon_violations`, which scored C (11) with this inlined as nested
    comprehensions -- and this module's header claims nothing here exceeds B (10). Selecting
    the fences and running them are separate jobs, so the split is the one the metric asks for.

    Args:
        one_file: Every fence of one file, in document order.

    Returns:
        ``{"path": ..., "fences": [[line, code], ...]}``, or None when no fence is a pycon fence
        without ``+RHIZA_SKIP``.
    """
    runnable = [
        [fence.line, fence.code] for fence in one_file if fence.language == PYCON_FENCE_LANGUAGE and not fence.skip
    ]
    return {"path": one_file[0].path, "fences": runnable} if runnable else None


def _tally(fences: list[Fence]) -> Tally:
    """Count the fences by what can be done with them.

    Split out of :func:`_report` rather than inlined there, which read more directly: the two
    together score C on cyclomatic complexity, and a fifth C block in this package is a
    fifth thing a reader has to accept an argument for. Counting and printing are genuinely
    separate jobs, so this is the decomposition the metric asks for rather than a contortion
    to satisfy it.

    Since toml and yaml joined, that argument has stopped being about taste: at B (7) here and
    B (10) there, one function doing both would land above ``complexity_max`` and fail
    ``rhiza-task complexity`` outright. So this split is now held by the gate rather than by
    the reader who remembers why it is here.

    Args:
        fences: Every fence in the tree.

    Returns:
        The counts, as a :class:`Tally`.
    """
    tally = Counter(_kind(fence) for fence in fences)
    unchecked = sorted(
        ((language, count) for language, count in tally.items() if language not in CHECKED_FENCE_LANGUAGES),
        key=lambda item: (-item[1], item[0]),
    )
    # B604 matches the *keyword name* `shell=` below and reads this as a subprocess call being
    # handed a shell. It is a field assignment on a frozen dataclass of integers, and the
    # nearest subprocess is two hundred lines away. Renaming the field to dodge the pattern
    # would cost the symmetry with `pycon`, `python`, `toml` and `yaml` -- which is the whole
    # reason the tuple became a record -- so the suppression is the cheaper trade.
    #
    # The marker sits on this line and not on `shell=` itself, which is where the finding is
    # reported and where it was first written. bandit locates a B604 at the keyword but does
    # its nosec bookkeeping against the enclosing call node, so a marker on the keyword line
    # suppresses the finding *and* then reports itself as unmatched -- one
    # `nosec encountered ... but no failed test` line in every `fmt` and `security` run, which
    # is noise in the two gates whose value is a clean signal. Here both agree and neither
    # fires. The marker carries no prose for the reason this file's header gives: bandit reads
    # anything after it as more test IDs.
    return Tally(  # nosec B604
        pycon=tally[PYCON_FENCE_LANGUAGE],
        python=tally[PYTHON_FENCE_LANGUAGE],
        shell=sum(tally[language] for language in SHELL_FENCE_LANGUAGES),
        toml=tally[TOML_FENCE_LANGUAGE],
        yaml=sum(tally[language] for language in YAML_FENCE_LANGUAGES),
        unchecked=unchecked,
    )


def _kind(fence: Fence) -> str:
    """Return the key a fence is counted under.

    Its language, except in two cases. A fence with none is ``(none)``, so the unchecked line
    has something to print. A skipped one has the flag added, which is not in
    :data:`CHECKED_FENCE_LANGUAGES` -- so it lands in the unchecked count by construction,
    rather than being tallied as checked when nothing looked at it.

    Args:
        fence: One fence.

    Returns:
        The tally key.
    """
    language = fence.language or "(none)"
    return f"{language} {SKIP_FLAG}" if fence.skip else language


def _report(fences: list[Fence], bash: str | None, yaml_ran: bool, files: int) -> bool:
    """Print the inventory and report whether anything was checkable.

    The unchecked count is printed rather than dropped because "0 examples" and "43 fences
    nothing looks at" both pass every other gate in this repository while documenting nothing
    verifiable. A reader seeing only a green line would take it for full coverage.

    Two of the five kinds can go unchecked on a machine that runs the gate fine otherwise --
    shell without bash, yaml without a provisioned parser -- and each gets its own line saying
    so. They are counted out of ``checked`` in that case rather than assumed sound, which is
    the same rule the tool guards elsewhere in this package follow.

    B (10) after toml and yaml were added, from B (6). The growth is one branch per kind that
    can be unavailable, which is open-ended rather than closed, so it gets a ceiling: **a
    sixth checkable language that needs provisioning takes this to C (12)**, and at that point
    the availability lines want a loop over ``(count, ran, noun)`` triples rather than a
    branch each. A kind that cannot go unavailable -- anything stdlib, as toml is -- costs
    nothing here and does not count against that. ``pycon`` is that kind: its driver needs
    only :mod:`doctest`, and a run that fails to report is a violation rather than an
    availability line.

    Args:
        fences: Every fence in the tree.
        bash: Path to bash, or None when it is absent.
        yaml_ran: Whether the yaml parser could be provisioned.
        files: How many markdown files were read.

    Returns:
        True when at least one fence was checked, so the caller can skip rather than pass.
    """
    tally = _tally(fences)
    checked = tally.pycon + tally.python + tally.toml + (tally.shell if bash else 0) + (tally.yaml if yaml_ran else 0)
    print(f"\n[INFO] {files} file(s), {len(fences)} fence(s): {checked} checked")
    print(
        f"[INFO] {tally.pycon} pycon, {tally.python} python, {tally.shell} shell, {tally.toml} toml, {tally.yaml} yaml"
    )
    if bash is None and tally.shell:
        print(f"[INFO] no working bash: {tally.shell} shell fence(s) went unchecked")
    if not yaml_ran and tally.yaml:
        print(f"[INFO] yaml parser unavailable: {tally.yaml} yaml fence(s) went unchecked")
    if tally.unchecked:
        listing = ", ".join(f"{count} {language}" for language, count in tally.unchecked)
        print(f"[INFO] {sum(count for _, count in tally.unchecked)} fence(s) not checkable: {listing}")
    return checked > 0
