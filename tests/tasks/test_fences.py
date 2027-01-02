"""``docs-examples``: the fence checker in ``tasks/fences.py``, and the gate that runs it."""

from __future__ import annotations

import runpy
import subprocess
from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed, Skip, lookup

# Aliased: the tests bind local `fences` lists all over this file, and the module would
# shadow them.
from rhiza_task.tasks import fences as fence_checker
from rhiza_task.tasks import (
    quality,
)

from ..conftest import Recorder


class TestDocsExamples:
    """``docs-examples``: the fence parser, the six checks, and the inventory.

    Hermetic like the rest of the suite. ``bash`` and ``uv_run`` are both patched, so the
    tests assert the argument vector each check *would* run -- ``bash -n`` over a throwaway
    script, ``uv run python`` over a generated one -- rather than provisioning either. That
    matters more here than elsewhere: this gate's whole job is to run other people's code,
    and a test that really ran it would execute the repository's own documentation.

    The toml check is the one exception, and it is asserted directly: :mod:`tomllib` is stdlib
    at this package's Python floor, so there is no subprocess to stand in for and no vector to
    assert -- the parse either happens in-process or the interpreter could not have run the
    test.
    """

    @staticmethod
    def _docs(cfg: Config, name: str, text: str) -> None:
        """Write one markdown file into the docs folder.

        Args:
            cfg: The resolved config.
            name: File name, e.g. ``guide.md``.
            text: The file's content.
        """
        folder = cfg.path("docs_folder")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)

    @staticmethod
    def _bash(monkeypatch: pytest.MonkeyPatch, code: int, stderr: str = "") -> list[list[str]]:
        """Patch out the ``bash -n`` probe and collect the vectors it would have run.

        Args:
            monkeypatch: pytest's patcher.
            code: The exit status every probe reports.
            stderr: The stderr every probe reports.

        Returns:
            The recorded argument vectors, appended to as the gate runs.
        """
        seen: list[list[str]] = []
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: "/bin/bash")

        def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            """Record the vector and report the canned outcome.

            Args:
                argv: The argument vector.
                **_kwargs: Ignored.

            Returns:
                A completed process carrying the canned status and stderr.
            """
            seen.append(argv)
            return subprocess.CompletedProcess(argv, code, "", stderr)

        monkeypatch.setattr(fence_checker.subprocess, "run", fake_run)
        return seen

    def test_dedents_a_fence_indented_inside_an_admonition(self) -> None:
        """A fence indented by an admonition compiles, because the body is dedented.

        Without the dedent every fence inside an mkdocs admonition or content tab is an
        ``IndentationError``, which would be a finding against this checker rather than the
        documentation -- and this repository's docs indent eight of them.
        """
        fences = fence_checker._fences("docs/x.md", '!!! tip "t"\n\n    ```python\n    x = 1\n    ```\n')
        assert [(f.line, f.language, f.code) for f in fences] == [(3, "python", "x = 1")]
        assert fence_checker._syntax_violations(fences) == []

    def test_keeps_only_the_language_from_an_attributed_fence(self) -> None:
        """``python title="x"`` is a python fence, and an unlabelled one carries no language.

        The opening pattern is permissive for a reason worth pinning: were it to miss an
        attributed fence, that fence's *closing* backticks would be read as the next opening
        one and every language after it would be wrong.
        """
        fences = fence_checker._fences("d.md", '```python title="a.py"\nx = 1\n```\n\n```\nplain\n```\n')
        assert [f.language for f in fences] == ["python", ""]

    @pytest.mark.parametrize(
        ("text", "line"),
        [
            pytest.param("```pip install x```\n\n```python\nx = (\n```\n", 4, id="after a code span"),
            pytest.param("``` python\nx = (\n```\n", 2, id="a space before the language"),
            pytest.param("~~~python\nx = (\n~~~\n", 2, id="tildes"),
            pytest.param("````python\nx = (\n````\n", 2, id="four backticks"),
        ],
    )
    def test_finds_every_way_markdown_writes_a_fence(self, text: str, line: int) -> None:
        """A broken example is reported however its fence is spelled (#384).

        Args:
            text: A markdown page with one python fence that does not parse.
            line: The line the violation is on.
        """
        violations = fence_checker._syntax_violations(fence_checker._fences("d.md", text))
        assert [v.split(": ")[0] for v in violations] == [f"d.md:{line}"]

    @pytest.mark.parametrize(("outer", "inner"), [("````", "```"), ("~~~", "```"), ("```", "~~~")])
    def test_a_fence_inside_another_is_content(self, outer: str, inner: str) -> None:
        """A page showing how to write a fence does not have that fence checked.

        Args:
            outer: The marker of the enclosing fence.
            inner: The marker of the fence it shows.
        """
        text = f"{outer}markdown\n{inner}python\nx = (\n{inner}\n{outer}\n\n```toml\na = 1\n```\n"
        assert [f.language for f in fence_checker._fences("d.md", text)] == ["markdown", "toml"]

    @pytest.mark.parametrize(
        ("page", "line"),
        [
            pytest.param("1. ```python\n   x = (\n   ```\n2. Done.\n", 2, id="numbered"),
            pytest.param("- ~~~python\n  x = (\n  ~~~\n", 2, id="bullet"),
            pytest.param("> ```python\n> x = (\n> ```\n", 2, id="quote"),
            pytest.param(">```python\n>x = (\n>```\n", 2, id="quote without spaces"),
            pytest.param("> - ```python\n>   x = (\n>   ```\n", 2, id="list in a quote"),
            pytest.param("- > ```python\n  > x = (\n  > ```\n", 2, id="quote in a list"),
            pytest.param("> ```python\n> x = (\n\nText.\n", 2, id="ended by its quote"),
            pytest.param("1. ```text\n   a\n   ```\n\n```python\nx = (\n```\n", 6, id="the fence after a list"),
        ],
    )
    def test_reads_fences_in_lists_and_block_quotes(
        self, cfg: Config, capsys: pytest.CaptureFixture[str], page: str, line: int
    ) -> None:
        """They were missed, and with them the next fence, whose markers then paired up wrongly (#410).

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
            page: The page, with one broken example.
            line: The line it breaks on.
        """
        self._docs(cfg, "guide.md", page)
        with pytest.raises(Failed, match=r"^1 broken example"):
            quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert f"docs/guide.md:{line}: python fence does not parse" in out
        assert "fence is never closed" not in out

    def test_a_sound_page_with_a_fence_on_a_list_line_passes(
        self, cfg: Config, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Its closing line was taken for an opening one, and reported as never closed (#410).

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        self._docs(cfg, "guide.md", "1. ```python\n   x = 1\n   ```\n2. Done.\n\n> ```python\n> y = 2\n> ```\n")
        quality.docs_examples(cfg)
        assert "2 fence(s): 2 checked" in capsys.readouterr().out

    @pytest.mark.parametrize("language", ["python", "text", ""])
    def test_fails_on_a_fence_that_is_never_closed(
        self, cfg: Config, capsys: pytest.CaptureFixture[str], language: str
    ) -> None:
        """It was dropped, so the gate passed over whatever was in it (#402).

        In a language nobody checks as well: the rest of the page is shown as code either way.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
            language: The fence's language.
        """
        self._docs(cfg, "guide.md", f"# Guide\n\n```{language}\nx = 1\n\nThe rest of the page.\n")
        with pytest.raises(Failed, match="broken example"):
            quality.docs_examples(cfg)
        assert "docs/guide.md:3: fence is never closed" in capsys.readouterr().out

    def test_bash_s_message_is_decoded_as_utf_8(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """Bash quotes the broken line, and the locale's encoding may not hold it (#412).

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        decoding: list[tuple[object, object]] = []

        def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            """Record how the output is to be decoded.

            Args:
                argv: The argument vector.
                **kwargs: The keyword arguments.

            Returns:
                A completed process that found nothing wrong.
            """
            decoding.append((kwargs.get("encoding"), kwargs.get("errors")))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: "/bin/bash")
        monkeypatch.setattr(fence_checker.subprocess, "run", fake_run)
        self._docs(cfg, "guide.md", "```bash\necho ok\n```\n")
        quality.docs_examples(cfg)
        assert decoding == [("utf-8", "replace")]

    def test_reports_a_python_fence_that_does_not_parse(self) -> None:
        """A malformed python fence is a violation, and a mere fragment is not.

        ``guards = (Guard("source_folder"),)`` in ``adding_a_task.md`` never imports
        ``Guard``, so resolving names would report the documentation as broken when it is
        only partial.
        """
        fences = fence_checker._fences("d.md", "```python\nx = (1,\n```\n\n```python\ny = Undefined(1)\n```\n")
        violations = fence_checker._syntax_violations(fences)
        assert len(violations) == 1
        # Line 2, the offending code, not line 1 where the fence opens.
        assert violations[0].startswith("d.md:2: python fence does not parse:")

    def test_a_bash_that_cannot_be_started_is_a_failure(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """Not a traceback, and not a fence that parses (#491).

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Scratch directory for the throwaway script.
        """

        def refuse(*_args: object, **_kwargs: object) -> None:
            """Stand in for the system refusing to run a file.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(fence_checker.subprocess, "run", refuse)
        fences = fence_checker._fences("d.md", "```bash\nls\n```\n")
        with pytest.raises(Failed, match=r"^bash cannot be started: "):
            fence_checker._shell_violations(fences, "/bin/bash", tmp_path)

    def test_reports_a_shell_fence_that_does_not_parse(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A non-zero ``bash -n`` is a violation, and the throwaway path is not in the message.

        bash reports against the scratch file and its own line numbers, neither of which the
        reader can act on; the fence's real location is the prefix instead.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Scratch directory for the throwaway script.
        """
        seen = self._bash(monkeypatch, 2, f"{tmp_path / 'fence.sh'}: line 2: syntax error\n")
        fences = fence_checker._fences("d.md", "```bash\nif true\n```\n")
        violations = fence_checker._shell_violations(fences, "/bin/bash", tmp_path)
        assert seen[0][:2] == ["/bin/bash", "-n"]
        assert violations == ["d.md:1: shell fence does not parse: fence: line 2: syntax error"]

    def test_falls_back_to_the_exit_status_when_bash_says_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A failure with empty stderr still reports, rather than producing an empty message.

        Args:
            monkeypatch: pytest's patcher.
            tmp_path: Scratch directory for the throwaway script.
        """
        self._bash(monkeypatch, 2, "")
        fences = fence_checker._fences("d.md", "```sh\nif true\n```\n")
        violations = fence_checker._shell_violations(fences, "/bin/bash", tmp_path)
        assert violations == ["d.md:1: shell fence does not parse: exit 2"]

    def test_reports_a_toml_fence_that_does_not_parse(self) -> None:
        """A malformed toml fence is a violation, and a table-less fragment is not.

        The fragment half is the one that matters: most toml under ``docs/`` is a handful of
        ``key = value`` lines quoted out of a ``[tool.rhiza-task]`` table, and rejecting those
        would report the documentation as broken for being an excerpt.
        """
        fences = fence_checker._fences(
            "d.md",
            "```toml\n[tool.rhiza-task\n```\n\n```toml\ncoverage_fail_under = 100\n```\n",
        )
        violations = fence_checker._toml_violations(fences)
        assert len(violations) == 1
        assert violations[0].startswith("d.md:1: toml fence does not parse:")

    def test_treats_a_tree_with_no_yaml_fence_as_nothing_to_provision(self, cfg: Config, recorder: Recorder) -> None:
        """No yaml fence means no subprocess at all, rather than an empty one.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which must stay empty.
        """
        fences = fence_checker._fences("d.md", "```python\nx = 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, cfg.root) == []
        assert recorder.tools() == []

    def test_provisions_a_yaml_parser_rather_than_depending_on_one(self, cfg: Config, recorder: Recorder) -> None:
        """The yaml check runs ``uv run --no-project --with pyyaml python <script>``.

        ``rhiza-task`` is a published CLI, so a runtime dependency is an install cost every
        consumer pays on every invocation. Two fences in this repository's own docs do not
        justify one, which is why the parser is provisioned for the length of a single call.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        # None, not []: uv_run is recorded rather than run, so the report file never appears --
        # which is exactly the "could not measure" case, and must not read as "all sound".
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        call = recorder.find("python")
        assert call.kind == "uv_run"
        assert call.flags == ["_tests/docs-examples/fence_yaml.py"]
        assert call.kwargs["withs"] == ("pyyaml",)
        assert call.kwargs["no_project"] is True
        # The fence reaches the parser as a file, so no escaping can corrupt indentation.
        assert (scratch / "yaml" / "0000.yaml").read_text() == "a: 1"
        assert (scratch / "yaml" / "index.txt").read_text() == "d.md:1"

    def test_returns_the_violations_the_yaml_parser_reported(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A report file written by the subprocess becomes one violation per line.

        ``uv_run`` is patched with a stand-in producing the *effect* the real script has --
        the report file -- which covers the path the verdict depends on without a parser.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)

        def fake_uv_run(*_args: object, **_kwargs: object) -> int:
            """Write both markers the provisioned script would have written.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Returns:
                Zero, as the script does whatever it found.
            """
            (scratch / "yaml" / "started.txt").write_text("ok")
            (scratch / "yaml" / "report.txt").write_text("d.md:1: yaml fence does not parse: bad\n")
            return 0

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        fences = fence_checker._fences("d.md", "```yaml\na: '\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) == ["d.md:1: yaml fence does not parse: bad"]

    def test_fails_when_the_yaml_checker_starts_and_does_not_finish(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A crash after ``import yaml`` is this repo's bug, so it is a violation, not a skip.

        The case the two marker files exist for. ``uv`` exits non-zero both when it cannot
        resolve pyyaml and when the script it provisioned dies, so the status cannot tell a
        missing network from a broken checker -- and before ``started.txt`` this returned None
        and reported itself as "parser unavailable", which is a pass.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        scratch.mkdir(parents=True, exist_ok=True)

        def fake_uv_run(*_args: object, **_kwargs: object) -> int:
            """Write only the started marker, as a script dying mid-run would leave it.

            Args:
                *_args: Ignored.
                **_kwargs: Ignored.

            Returns:
                A non-zero status, as a crashing script does.
            """
            (scratch / "yaml" / "started.txt").write_text("ok")
            return 1

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        violations = fence_checker._yaml_violations(fences, cfg, scratch)
        assert violations == ["fence_yaml.py: the yaml checker started and did not finish (exit 1)"]

    def test_discards_a_started_marker_left_by_an_earlier_run(self, cfg: Config, recorder: Recorder) -> None:
        """A stale start marker is removed, so an unprovisionable run cannot look like a crash.

        Without the unlink the previous run's marker would survive, `report.txt` would be
        absent, and a machine with no network would be reported as a broken checker -- the
        distinction the markers exist to draw, inverted.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which records rather than running the script.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "yaml").mkdir(parents=True, exist_ok=True)
        (scratch / "yaml" / "started.txt").write_text("last time")
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        assert recorder.tools() == ["python"]

    def test_discards_a_yaml_report_left_by_an_earlier_run(self, cfg: Config, recorder: Recorder) -> None:
        """A stale report is removed first, so its verdict cannot be read as this run's.

        Without the unlink a run whose parser could not be provisioned would return the
        *previous* run's violations, which is worse than either honest answer.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which records rather than runs the script.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "yaml").mkdir(parents=True, exist_ok=True)
        (scratch / "yaml" / "report.txt").write_text("d.md:9: last time's verdict\n")
        fences = fence_checker._fences("d.md", "```yaml\na: 1\n```\n")
        assert fence_checker._yaml_violations(fences, cfg, scratch) is None
        assert recorder.tools() == ["python"]

    def test_counts_yaml_fences_as_unchecked_when_the_parser_is_unavailable(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unprovisionable parser leaves the yaml fences counted, not assumed sound.

        The same rule the missing-bash line follows: a fact about the machine must not fail
        the gate, and must not be reported as coverage either.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which stands in for the unprovisionable parser.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```yaml\na: 1\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "yaml parser unavailable: 1 yaml fence(s) went unchecked" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert recorder.tools() == ["python"]

    def test_counts_the_toml_and_yaml_fences_in_the_inventory_line(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The summary names all five kinds, so a reader can see which half was measured.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        monkeypatch.setattr(fence_checker, "_yaml_violations", lambda *_args: [])
        self._docs(cfg, "g.md", "```toml\nx = 1\n```\n\n```yaml\na: 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "0 pycon, 0 python, 0 shell, 1 toml, 1 yaml" in out
        assert "1 file(s), 2 fence(s): 2 checked" in out

    @staticmethod
    def _doctest_in_process(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
        """Stand ``uv_run`` in for by running the pycon driver in this process.

        Hermetic still -- no subprocess starts -- but the *real* driver runs, so these tests
        assert what doctest reports rather than a canned report. That is the part worth
        asserting: the line arithmetic and the ELLIPSIS flag live in the generated script, and
        a fake that wrote ``report.json`` itself would test neither. The examples fed to it
        are arithmetic and prints, so running them here registers nothing.

        Args:
            monkeypatch: pytest's patcher.

        Returns:
            The positional arguments of each call, appended to as the gate runs.
        """
        calls: list[tuple[object, ...]] = []

        def fake_uv_run(*args: object, cwd: Path, **_kwargs: object) -> int:
            """Run the generated driver in-process, as ``uv run python <script>`` would.

            Args:
                *args: The tool and the script's repository-relative path.
                cwd: The repository root.
                **_kwargs: Ignored.

            Returns:
                Zero, as the driver does whatever it found.
            """
            calls.append(args)
            runpy.run_path(str(cwd / str(args[1])), run_name="__main__")
            return 0

        monkeypatch.setattr(fence_checker, "uv_run", fake_uv_run)
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        return calls

    def test_a_passing_pycon_fence_is_doctested_and_counted(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Every pycon fence of a file runs as one doctest, so a name carries across fences.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        calls = self._doctest_in_process(monkeypatch)
        self._docs(cfg, "g.md", "```pycon\n>>> v = 7\n```\n\nprose\n\n```pycon\n>>> print(v * 6)\n42\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "2 pycon, 0 python, 0 shell, 0 toml, 0 yaml" in out
        assert "1 file(s), 2 fence(s): 2 checked" in out
        # One run for the whole tree, in the project environment -- not `--no-project`, since
        # the examples import the package.
        assert calls == [("python", "_tests/docs-examples/pycon_fences.py")]

    def test_reports_stale_pycon_output_at_the_example_line(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A stale output fails the gate, located at the ``>>>`` line that printed it.

        The file line, not the fence's or the doctest's own offset: line 6 is the second
        example of the second fence, which is only right if the fence's opening line is added
        to doctest's zero-based position within the body.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        self._doctest_in_process(monkeypatch)
        self._docs(cfg, "g.md", "```pycon\n>>> v = 1\n```\n\n```pycon\n>>> v\n1\n>>> v + 1\n3\n```\n")
        with pytest.raises(Failed, match="1 broken example"):
            quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "docs/g.md:8: pycon output is stale" in out
        assert "expected: '3'" in out
        assert "actual:   '2'" in out

    def test_reports_an_example_that_raises(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unexpected exception is a violation naming its type, at the example's line.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>> 1 / 0\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        assert fence_checker._pycon_violations([fences], cfg, scratch) == [
            "d.md:2: pycon example raised ZeroDivisionError: division by zero"
        ]

    def test_ellipsis_matches_the_varying_part_of_an_output(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """``...`` in an expected output matches anything, and elsewhere comparison is exact.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>> print('at 0x7f3a, done')\nat ..., done\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        assert fence_checker._pycon_violations([fences], cfg, scratch) == []

    def test_reports_a_pycon_fence_with_malformed_prompts(self, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """A prompt doctest cannot parse is a violation, and the file's other fences still run.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
        """
        self._doctest_in_process(monkeypatch)
        fences = fence_checker._fences("d.md", "```pycon\n>>>x = 1\n```\n\n```pycon\n>>> 2\n3\n```\n")
        scratch = cfg.root / "_tests" / "docs-examples"
        violations = fence_checker._pycon_violations([fences], cfg, scratch)
        assert len(violations) == 2
        assert violations[0].startswith("d.md:1: pycon fence is malformed:")
        assert violations[1].startswith("d.md:6: pycon output is stale")

    def test_a_skipped_pycon_fence_is_not_run_and_is_counted_as_unchecked(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``+RHIZA_SKIP`` keeps a fence out of the doctest, and the inventory says so.

        The fence would fail if run, so a pass proves it was not; and the only other fence
        is python, so no driver is started at all.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which would record a driver run.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```pycon +RHIZA_SKIP\n>>> 1\n2\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "0 pycon, 1 python" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert "1 fence(s) not checkable: 1 pycon +RHIZA_SKIP" in out
        assert recorder.tools() == []

    def test_a_result_block_is_counted_as_unchecked_and_not_run(
        self, cfg: Config, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A legacy ``result`` block is named on the unchecked line, never diffed. See #196.

        The block disagrees with its python on purpose, so a pass proves nothing ran it --
        and the unchecked line is what keeps the retirement visible rather than silent.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder, which would record a run of the python above it.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nprint('one')\n```\n\n```result\ntwo\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "1 file(s), 2 fence(s): 1 checked" in out
        assert "1 fence(s) not checkable: 1 result" in out
        assert recorder.tools() == []

    def test_a_pycon_driver_that_writes_no_report_is_a_violation(self, cfg: Config, recorder: Recorder) -> None:
        """A run that did not finish documents nothing, so it fails rather than passes.

        The recorder runs nothing, which is exactly a driver that never wrote its report --
        and a report left by an earlier run is removed first, so it cannot stand in.

        Args:
            cfg: The resolved config.
            recorder: The uv recorder.
        """
        scratch = cfg.root / "_tests" / "docs-examples"
        (scratch / "pycon").mkdir(parents=True)
        (scratch / "pycon" / "report.json").write_text("[]")
        fences = fence_checker._fences("d.md", "```pycon\n>>> 1\n1\n```\n")
        assert fence_checker._pycon_violations([fences], cfg, scratch) == [
            "pycon_fences.py: the pycon checker did not finish (exit 0)"
        ]
        assert recorder.tools() == ["python"]

    def test_skips_when_the_docs_folder_holds_no_checkable_fence(
        self, cfg: Config, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A tree of ``mermaid`` and unlabelled fences measured nothing, so it skips.

        Passing would be the failure this gate exists to prevent: 100 percent docstring
        coverage over documentation carrying nothing runnable already reads as green.

        ``mermaid`` rather than the ``toml`` this used to use: toml is checked now, so a toml
        fence is no longer an example of something nothing looks at. Keeping it would have
        left a test asserting a skip that the gate is right not to take.

        Args:
            cfg: The resolved config.
            capsys: pytest's output capture.
        """
        self._docs(cfg, "conf.md", "```mermaid\ngraph TD;\n```\n\n```\nplain\n```\n")
        with pytest.raises(Skip, match="no checkable fence"):
            quality.docs_examples(cfg)
        assert "2 fence(s) not checkable: 1 (none), 1 mermaid" in capsys.readouterr().out

    def test_counts_shell_fences_as_unchecked_when_bash_is_absent(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No bash means the shell fences go uncounted as checked, and the gate says so.

        A stock Windows runner has no bash, and Windows is in the matrix deliberately. That
        is a fact about the machine, so it must not fail the gate -- the same reasoning as a
        tool guard raising Skip.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```bash\nls\n```\n\n```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "no working bash: 1 shell fence(s) went unchecked" in out
        assert "1 file(s), 2 fence(s): 1 checked" in out

    def test_fails_on_a_broken_fence_and_names_it(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One unparseable fence fails the gate, with its file and line in the output.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nx = (1,\n```\n")
        with pytest.raises(Failed, match="1 broken example"):
            quality.docs_examples(cfg)
        assert "docs/g.md:2: python fence does not parse" in capsys.readouterr().out

    def test_passes_a_clean_tree_and_checks_the_shell_fences(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """With bash present every shell fence is probed, and a clean tree passes.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        seen = self._bash(monkeypatch, 0)
        self._docs(cfg, "a.md", "```bash\nls\n```\n")
        self._docs(cfg, "b.md", "```python\nx = 1\n```\n")
        quality.docs_examples(cfg)
        assert len(seen) == 1
        assert "2 file(s), 2 fence(s): 2 checked" in capsys.readouterr().out

    def test_checks_the_readme_data_fences_and_not_its_code_fences(self, cfg: Config) -> None:
        """README contributes toml and yaml only, because ``rhiza-test`` owns its code fences.

        The division is by *language* rather than by file, which is what lets both gates cover
        README without two of them reporting one fact.

        Args:
            cfg: The resolved config.
        """
        (cfg.root / "README.md").write_text(
            "```python\nx = 1\n```\n\n```bash\nls\n```\n\n```toml\na = 1\n```\n\n```yaml\nb: 2\n```\n"
        )
        found = fence_checker._readme_fences(cfg)
        assert [fence.language for fence in found] == ["toml", "yaml"]

    def test_tolerates_a_repository_with_no_readme(self, cfg: Config) -> None:
        """A missing README is not a failure: this gate's subject is the docs tree.

        Args:
            cfg: The resolved config.
        """
        assert not (cfg.root / "README.md").exists()
        assert fence_checker._readme_fences(cfg) == []

    def test_fails_on_a_broken_readme_toml_fence_and_names_both_scopes(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A malformed toml fence in README fails the gate, and the summary names README.

        The summary matters as much as the failure. Data fences are checked in two places now,
        so a message naming only the docs folder would point a reader at the wrong file for
        half of what it reports.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```python\nx = 1\n```\n")
        (cfg.root / "README.md").write_text("```toml\n[tool.rhiza-task\n```\n")
        with pytest.raises(Failed, match=r"under docs and README\.md"):
            quality.docs_examples(cfg)
        out = capsys.readouterr().out
        assert "README.md:1: toml fence does not parse" in out
        assert "README.md: 1 data fence(s) checked" in out

    def test_measures_the_readme_even_when_the_docs_tree_has_nothing(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A README data fence is a measurement, so the gate passes rather than skipping.

        Skipping would say "nothing was checked" while a toml fence had just been parsed --
        the inverse of the silent-pass this gate exists to prevent, and just as untrue.

        Args:
            cfg: The resolved config.
            monkeypatch: pytest's patcher.
            capsys: pytest's output capture.
        """
        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: None)
        self._docs(cfg, "g.md", "```mermaid\ngraph TD;\n```\n")
        (cfg.root / "README.md").write_text("```toml\na = 1\n```\n")
        quality.docs_examples(cfg)
        assert "README.md: 1 data fence(s) checked" in capsys.readouterr().out

    def test_is_guarded_on_the_docs_folder(self, cfg: Config) -> None:
        """A repository with no docs tree skips through the guard, rather than failing.

        Args:
            cfg: The resolved config.
        """
        spec = lookup("docs-examples")
        assert [guard.folder for guard in spec.guards] == ["docs_folder"]
        with pytest.raises(Skip, match="docs_folder"):
            spec.guards[0].check(cfg.root, cfg.folders)

    def test_needs_install_because_the_examples_import_the_project(self) -> None:
        """The executed half imports the project's own packages, as ``rhiza-test`` does."""
        assert lookup("docs-examples").needs == ("install",)


@pytest.mark.parametrize(("bash", "yaml_ran"), [("/bin/bash", True), (None, False)])
def test_unchecked_fences_are_reported_only_when_there_are_some(
    capsys: pytest.CaptureFixture[str], bash: str | None, yaml_ran: bool
) -> None:
    """A line about a missing tool is for fences that needed it.

    Args:
        capsys: pytest's output capture.
        bash: The bash found.
        yaml_ran: Whether the yaml parser ran.
    """
    shell, yaml = (fence_checker.Fence("a.md", 1, language, "x") for language in ("bash", "yaml"))
    fence_checker._report([fence_checker.Fence("a.md", 1, "python", "x")], None, False, 1)
    assert "unchecked" not in capsys.readouterr().out
    fence_checker._report([shell, yaml], bash, yaml_ran, 1)
    assert capsys.readouterr().out.count("went unchecked") == (0 if bash else 2)


def test_the_fence_drivers_report_a_crash_themselves(cfg: Config, recorder: Recorder) -> None:
    """Both are run unchecked, because a missing report says more than the exit status.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder, which writes no report.
    """
    scratch = cfg.root / "_tests" / "docs-examples"
    scratch.mkdir(parents=True)
    recorder.codes = [1, 1, 1]
    found = [fence_checker.Fence("a.md", 1, "yaml", "a: 1"), fence_checker.Fence("a.md", 5, "pycon", ">>> 1\n1")]
    assert fence_checker._yaml_violations(found, cfg, scratch) is None
    assert fence_checker._yaml_violations(found, cfg, scratch) is None
    assert fence_checker._pycon_violations([found], cfg, scratch) == [
        "pycon_fences.py: the pycon checker did not finish (exit 1)"
    ]


class TestReadme:
    """The code in ``README.md``, which ``rhiza-test`` checks."""

    BROKEN = "```python\nx = (\n```\n\n```shell\nif\n```\n\n```toml\na = \n```\n"

    @staticmethod
    def _shell(monkeypatch: pytest.MonkeyPatch, rejects: str) -> list[str]:
        """Stand in for bash, and return the scripts it is given.

        Args:
            monkeypatch: pytest's patcher.
            rejects: The one script it finds fault with.
        """
        seen: list[str] = []

        def problem(code: str, _bash: str, _script: Path) -> str | None:
            """Record the script and judge it."""
            seen.append(code)
            return "syntax error" if code == rejects else None

        monkeypatch.setattr(fence_checker.shutil, "which", lambda _name: "/bin/bash")
        monkeypatch.setattr(fence_checker, "_shell_problem", problem)
        return seen

    def test_a_readme_is_required(self, cfg: Config) -> None:
        """Neither none nor an empty one will do."""
        for text in (None, "\n"):
            if text is not None:
                (cfg.root / "README.md").write_text(text)
            with pytest.raises(Failed, match=r"README\.md is missing or empty"):
                fence_checker.check_readme(cfg)

    def test_broken_code_fails_and_broken_data_is_left_to_docs_examples(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Each at its line, and all in one run."""
        self._shell(monkeypatch, "if")
        (cfg.root / "README.md").write_text(self.BROKEN)
        with pytest.raises(Failed, match=r"2 broken example\(s\) in README\.md"):
            fence_checker.check_readme(cfg)
        out = capsys.readouterr().out
        assert "README.md:2: python fence does not parse" in out
        assert "README.md:5: shell fence does not parse: syntax error" in out
        assert "toml fence" not in out

    def test_a_flagged_fence_and_a_drawn_tree_are_left_out(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A tree is no script, but a command may print one of its characters."""
        seen = self._shell(monkeypatch, "if")
        tree, command = "```bash\nsrc (x)\n├── a\n```\n", "```sh\necho '│'\n```\n"
        flagged = self.BROKEN.replace("python\n", "python +RHIZA_SKIP\n").replace("shell\n", "shell +RHIZA_SKIP\n")
        (cfg.root / "README.md").write_text(flagged + tree + command, encoding="utf-8")
        fence_checker.check_readme(cfg)
        assert seen == [":\n", "echo '│'"]
        assert "1 python +RHIZA_SKIP, 1 shell +RHIZA_SKIP" in capsys.readouterr().out

    def test_a_bash_that_cannot_parse_anything_is_not_believed(
        self, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The WSL launcher of Windows, with no distribution installed."""
        seen = self._shell(monkeypatch, ":\n")
        (cfg.root / "README.md").write_text("```bash\nls\n```\n")
        fence_checker.check_readme(cfg)
        assert seen == [":\n"]
        assert "no working bash: 1 shell fence(s) went unchecked" in capsys.readouterr().out

    def test_the_transcripts_are_run(self, cfg: Config, recorder: Recorder) -> None:
        """In the project's environment, from a folder of their own."""
        (cfg.root / "README.md").write_text("```pycon\n>>> 1\n1\n```\n")
        with pytest.raises(Failed):
            fence_checker.check_readme(cfg)
        assert recorder.find("python").flags == ["_tests/readme-examples/pycon_fences.py"]
