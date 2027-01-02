"""The pages ``book-nav`` finds outside the menu, in ``rhiza_task.tasks.menu``."""

from __future__ import annotations

from pathlib import Path

import pytest

from rhiza_task.config import Config
from rhiza_task.spec import Failed
from rhiza_task.tasks import book as book_tasks
from rhiza_task.tasks.menu import pages_outside

from ..conftest import Recorder

pytestmark = pytest.mark.usefixtures("recorder")


def write(root: Path, *pages: str) -> None:
    """Write some pages below the docs folder.

    Args:
        root: The repository root.
        *pages: Their paths, relative to the docs folder.
    """
    for page in pages:
        path = root / "docs" / page
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# A page\n", encoding="utf-8")


def test_names_the_pages_no_entry_leads_to(cfg: Config) -> None:
    """In order, and a page with the same name in another folder does not count as named.

    Args:
        cfg: The resolved config.
    """
    write(cfg.root, "index.md", "lost.md", "api/index.md", "api/deep/lost.md")
    assert pages_outside(cfg, "", ["./index.md"]) == ["api/deep/lost.md", "api/index.md", "lost.md"]


def test_a_folder_in_the_menu_stands_for_its_pages(cfg: Config) -> None:
    """Plugins that write part of a menu are given a folder.

    Args:
        cfg: The resolved config.
    """
    write(cfg.root, "api/index.md", "api/deep/a.md", "apis.md")
    assert pages_outside(cfg, "", ["api/"]) == ["apis.md"]


def test_leaves_out_what_mkdocs_does_not_publish(cfg: Config) -> None:
    """Hidden files, the theme's templates, and a README beside an index.

    Args:
        cfg: The resolved config.
    """
    write(cfg.root, ".hidden.md", ".cache/a.md", "templates/a.md", "b/README.md", "b/index.md", "c/README.md")
    write(cfg.root, "d/templates/a.md")
    assert pages_outside(cfg, "", ["b/index.md"]) == ["c/README.md", "d/templates/a.md"]


@pytest.mark.parametrize(
    ("patterns", "outside"),
    [
        ("a.md", ["drafts/new/b.md", "drafts.md"]),
        ("drafts/", ["a.md", "drafts.md"]),
        ("/new/", ["a.md", "drafts/new/a.md", "drafts/new/b.md", "drafts.md"]),
        ("new/", ["a.md", "drafts.md"]),
        ("a.md/", ["a.md", "drafts/new/a.md", "drafts/new/b.md", "drafts.md"]),
        ("**/new/", ["a.md", "drafts.md"]),
        ("drafts/*/a.md", ["a.md", "drafts/new/b.md", "drafts.md"]),
        ("*.md\n\n  # kept\n  !a.md", ["a.md", "drafts/new/a.md"]),
    ],
)
@pytest.mark.parametrize("key", ["not_in_nav", "exclude_docs"])
def test_a_project_can_say_that_a_page_is_in_no_menu(cfg: Config, key: str, patterns: str, outside: list[str]) -> None:
    """With mkdocs's own settings, whose patterns are those of ``.gitignore``.

    Args:
        cfg: The resolved config.
        key: The setting.
        patterns: Its value.
        outside: The pages still reported.
    """
    write(cfg.root, "a.md", "drafts.md", "drafts/new/a.md", "drafts/new/b.md")
    config = f"site_name: demo\n{key}: |\n  {patterns}\nextra:\n  drafts.md\n"
    assert pages_outside(cfg, config, []) == outside


def test_leaves_out_what_the_project_does_not_own(cfg: Config, recorder: Recorder) -> None:
    """A file git ignores was made by a build, and one of the template's comes back with a sync.

    Args:
        cfg: The resolved config.
        recorder: The uv recorder, which answers for git.
    """
    write(cfg.root, "reports/a.md", "ours.md", "theirs.md", "their own.md", "excluded.md")
    recorder.outputs = ["docs/reports/a.md\0docs/reports/b.md\0"] * 2
    lock = cfg.root / ".rhiza" / "template.lock"
    lock.parent.mkdir(exist_ok=True)
    lock.write_text("exclude:\n- docs/excluded.md\nfiles:\n- docs/theirs.md\n- 'docs/their own.md'\nref: v1\n")
    assert pages_outside(cfg, "", []) == ["excluded.md", "ours.md"]
    lock.write_text("files: []\n")
    assert pages_outside(cfg, "", []) == ["excluded.md", "ours.md", "their own.md", "theirs.md"]
    asked = recorder.calls[0]
    assert asked.tool == "git"
    assert asked.flags == ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", "docs"]
    assert asked.kwargs["cwd"] == cfg.root


def test_book_nav_warns_and_fails_only_when_told_to(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The site works without the page in its menu, so publishing goes on by default.

    Args:
        repo: The repository root.
        capsys: pytest's output capture.
    """
    write(repo, "index.md", "lost.md")
    (repo / "mkdocs.yml").write_text("nav:\n  - index.md\n")
    (repo / "_book").mkdir()
    (repo / "_book" / "index.html").write_text("x")
    book_tasks.book_nav(Config.load(root=repo))
    assert "[WARN] not in the menu, so no reader finds it: lost.md" in capsys.readouterr().out
    strict = Config.load(root=repo, book_nav_strict=True)
    with pytest.raises(Failed, match=r"1 page\(s\) missing from `nav`") as failure:
        book_tasks.book_nav(strict)
    assert failure.value.code == 1
    assert "[ERROR] not in the menu, so no reader finds it: lost.md" in capsys.readouterr().out
    (repo / "docs" / "lost.md").unlink()
    book_tasks.book_nav(strict)
