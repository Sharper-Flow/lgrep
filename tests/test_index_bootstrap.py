"""Tests for first-use symbol index bootstrap on unindexed git checkouts.

Covers the approved objective:
- A symbol query against an unindexed linked worktree builds that
  worktree's own index under its own key, seeded from an indexed sibling
  checkout, and answers from the worktree's own files.
- A first query with no indexed sibling runs a full index.
- Creating a new index deletes indexes whose repo_path no longer exists
  and keeps ``github:`` keys.
- Non-git folders and github keys keep the "not indexed" error contract.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from lgrep.storage.index_store import CodeIndex, IndexStore, _repo_key

if TYPE_CHECKING:
    from pathlib import Path


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )


def _commit_all(cwd: Path, message: str) -> None:
    _git("add", ".", cwd=cwd)
    _git("commit", "-m", message, cwd=cwd)


@pytest.fixture
def split_repo(tmp_path):
    """Trunk repo plus a linked worktree whose file sets differ.

    Returns (trunk, worktree) where:
    - src/shared.py declares authenticate() in both, returning "trunk"
      vs "worktree";
    - src/trunk_only.py is committed to trunk after the worktree was
      created, so only trunk has it;
    - src/worktree_only.py exists only in the worktree (uncommitted).
    """
    trunk = tmp_path / "trunk"
    (trunk / "src").mkdir(parents=True)
    (trunk / "src" / "shared.py").write_text('def authenticate():\n    return "trunk"\n')
    # Identical in both checkouts: carries the call occurrence that
    # search_references matches.
    (trunk / "src" / "usage.py").write_text("def call_auth():\n    return authenticate()\n")
    _git("init", cwd=trunk)
    _commit_all(trunk, "init")
    worktree = tmp_path / "wt"
    _git("worktree", "add", str(worktree), cwd=trunk)
    (trunk / "src" / "trunk_only.py").write_text("def trunk_only_symbol():\n    return 1\n")
    _commit_all(trunk, "trunk-only file")
    (worktree / "src" / "worktree_only.py").write_text(
        "def worktree_only_symbol():\n    return 2\n"
    )
    (worktree / "src" / "shared.py").write_text('def authenticate():\n    return "worktree"\n')
    return trunk, worktree


class TestGitCommonDir:
    def test_linked_worktrees_share_one_common_dir(self, split_repo):
        from lgrep.tools._index_bootstrap import git_common_dir

        trunk, worktree = split_repo
        assert git_common_dir(trunk) == git_common_dir(worktree)

    def test_non_git_dir_returns_none(self, tmp_path):
        from lgrep.tools._index_bootstrap import git_common_dir

        plain = tmp_path / "plain"
        plain.mkdir()
        assert git_common_dir(plain) is None


class TestSeededFirstQuery:
    """First query against an unindexed linked worktree of an indexed trunk."""

    def test_identical_content_seed_publishes_worktree_identity(self, tmp_path, monkeypatch):
        from lgrep.parser.extractor import SymbolExtractor
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        trunk = tmp_path / "trunk"
        (trunk / "src").mkdir(parents=True)
        (trunk / "src" / "shared.ts").write_text("function identical() { return 1; }\n")
        _git("init", cwd=trunk)
        _commit_all(trunk, "fixture")
        worktree = tmp_path / "linked"
        _git("worktree", "add", "-b", "linked", str(worktree), cwd=trunk)
        store_dir = tmp_path / "store"
        index_folder(str(trunk), storage_dir=store_dir)
        saved = []
        save = IndexStore.save

        def record_save(self, index):
            saved.append(index.repo_path)
            return save(self, index)

        def reject_parse(*args, **kwargs):
            pytest.fail("identical-content seeding must not reparse unchanged files")

        monkeypatch.setattr(IndexStore, "save", record_save)
        monkeypatch.setattr(SymbolExtractor, "extract_full", reject_parse)
        found = search_symbols("identical", str(worktree), storage_dir=store_dir)
        assert found["total_matches"] == 1
        assert found["index_refreshed"] is True
        assert saved == [str(worktree.resolve())]
        IndexStore._cache.clear()
        store = IndexStore(store_dir)
        target_index = store.load(str(worktree.resolve()))
        seed_index = store.load(str(trunk.resolve()))
        assert target_index.repo_path == str(worktree.resolve())
        assert seed_index.repo_path == str(trunk.resolve())
        assert target_index.files == seed_index.files

    def test_search_symbols_builds_worktree_key_and_answers_from_worktree(
        self, split_repo, tmp_path
    ):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        found = search_symbols("worktree_only_symbol", str(worktree), storage_dir=store_dir)

        assert "error" not in found
        assert found["total_matches"] == 1
        assert found["index_refreshed"] is True

        store = IndexStore(storage_dir=store_dir)
        trunk_index = store.load(str(trunk.resolve()))
        worktree_index = store.load(str(worktree.resolve()))
        # Each checkout holds its own index under its own key.
        assert trunk_index is not None
        assert worktree_index is not None
        assert _repo_key(str(trunk.resolve())) != _repo_key(str(worktree.resolve()))
        # The worktree index describes the worktree's own file set.
        assert "src/worktree_only.py" in worktree_index.files
        assert "src/trunk_only.py" not in worktree_index.files
        # A trunk-only symbol is not served from the trunk's index.
        miss = search_symbols("trunk_only_symbol", str(worktree), storage_dir=store_dir)
        assert "error" not in miss
        assert miss["total_matches"] == 0

    def test_get_symbols_serves_worktree_body_after_seed(self, split_repo, tmp_path):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        result = get_symbols(
            ["src/shared.py:function:authenticate"], str(worktree), storage_dir=store_dir
        )

        assert "error" not in result
        assert 'return "worktree"' in result["symbols"][0]["source"]

    def test_get_symbols_bootstraps_unindexed_worktree(self, split_repo, tmp_path):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        result = get_symbols(
            ["src/worktree_only.py:function:worktree_only_symbol"],
            str(worktree),
            storage_dir=store_dir,
        )

        assert "error" not in result
        assert result["symbols"][0].get("error") != "not_found"

    def test_search_references_bootstraps_unindexed_worktree(self, split_repo, tmp_path):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_references import search_references

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        result = search_references("authenticate", str(worktree), storage_dir=store_dir)

        assert "error" not in result
        assert result["total_matches"] >= 1
        assert all(row["file_path"].startswith("src/") for row in result["results"])


class TestUnseededFullIndex:
    def test_explicit_writer_publication_wins_while_bootstrap_waits(
        self, split_repo, tmp_path, monkeypatch
    ):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from threading import Event

        from lgrep.parser.extractor import SymbolExtractor
        from lgrep.tools._index_bootstrap import ensure_symbol_index
        from lgrep.tools.index_folder import index_folder

        _, worktree = split_repo
        store_dir = tmp_path / "store"
        parsing, release, waiting = Event(), Event(), Event()
        original_extract = SymbolExtractor.extract_full
        original_lock = IndexStore.repo_lock
        parses = []

        def held_extract(self, file_path, *args, **kwargs):
            parses.append(file_path)
            if len(parses) == 1:
                parsing.set()
                assert release.wait(10)
            return original_extract(self, file_path, *args, **kwargs)

        @contextmanager
        def observed_lock(self, repo_path):
            if parsing.is_set():
                waiting.set()
            with original_lock(self, repo_path):
                yield

        monkeypatch.setattr(SymbolExtractor, "extract_full", held_extract)
        monkeypatch.setattr(IndexStore, "repo_lock", observed_lock)
        with ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(index_folder, str(worktree), store_dir)
            try:
                assert parsing.wait(10)
                reader = pool.submit(ensure_symbol_index, str(worktree), store_dir)
                assert waiting.wait(10)
            finally:
                release.set()
            assert "error" not in writer.result(timeout=10)
            assert reader.result(timeout=10)
        assert len(parses) == 3
        assert IndexStore(store_dir).load(str(worktree)).repo_path == str(worktree.resolve())

    def test_concurrent_bootstraps_share_one_physical_build(
        self, split_repo, tmp_path, monkeypatch
    ):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from threading import Event, Lock

        from lgrep.parser.extractor import SymbolExtractor
        from lgrep.tools._index_bootstrap import ensure_symbol_index

        _, worktree = split_repo
        store_dir = tmp_path / "store"
        first_parse = Event()
        release = Event()
        second_waiting = Event()
        guard = Lock()
        parses = []
        attempts = 0
        original_extract = SymbolExtractor.extract_full
        original_lock = IndexStore.repo_lock

        def held_extract(self, file_path, *args, **kwargs):
            with guard:
                parses.append(file_path)
                first = len(parses) == 1
            if first:
                first_parse.set()
                assert release.wait(10)
            return original_extract(self, file_path, *args, **kwargs)

        @contextmanager
        def observed_lock(self, repo_path):
            nonlocal attempts
            with guard:
                attempts += 1
                if attempts == 2:
                    second_waiting.set()
            with original_lock(self, repo_path):
                yield

        monkeypatch.setattr(SymbolExtractor, "extract_full", held_extract)
        monkeypatch.setattr(IndexStore, "repo_lock", observed_lock)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(ensure_symbol_index, str(worktree), store_dir)
            try:
                assert first_parse.wait(10)
                second = pool.submit(ensure_symbol_index, str(worktree), store_dir)
                assert second_waiting.wait(10)
            finally:
                release.set()
            assert first.result(timeout=10)
            assert second.result(timeout=10)
        assert len(parses) == 3
        assert len(set(parses)) == 3

    def test_first_query_without_indexed_sibling_runs_full_index(self, split_repo, tmp_path):
        from lgrep.tools.search_symbols import search_symbols

        _, worktree = split_repo
        store_dir = tmp_path / "store"

        found = search_symbols("worktree_only_symbol", str(worktree), storage_dir=store_dir)

        assert "error" not in found
        assert found["total_matches"] == 1
        store = IndexStore(storage_dir=store_dir)
        assert store.list_repos() == [str(worktree.resolve())]


class TestGonePathsPrunedOnCreate:
    def test_creating_an_index_deletes_gone_path_indexes_and_keeps_github(
        self, split_repo, tmp_path
    ):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"
        store = IndexStore(storage_dir=store_dir)

        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        # A second indexed checkout that is then deleted from disk.
        doomed = tmp_path / "doomed"
        (doomed / "src").mkdir(parents=True)
        (doomed / "src" / "a.py").write_text("def doomed_symbol():\n    return 1\n")
        _git("init", cwd=doomed)
        _commit_all(doomed, "init")
        assert "error" not in index_folder(str(doomed), storage_dir=store_dir)
        doomed_key = str(doomed.resolve())
        assert store.load(doomed_key) is not None
        shutil.rmtree(doomed)

        # A remote key has no local path at all and must survive the sweep.
        store.save(
            CodeIndex(
                repo_path="github:owner/repo@main",
                files={"a.py": "h"},
                symbols={
                    "a.py:function:f": {
                        "id": "a.py:function:f",
                        "name": "f",
                        "kind": "function",
                        "file_path": "a.py",
                        "start_byte": 0,
                        "end_byte": 1,
                    }
                },
            )
        )

        # First query against the unindexed worktree creates a new index.
        found = search_symbols("worktree_only_symbol", str(worktree), storage_dir=store_dir)
        assert "error" not in found

        assert store.load(doomed_key) is None
        assert store.load("github:owner/repo@main") is not None
        assert store.load(str(worktree.resolve())) is not None
        assert store.load(str(trunk.resolve())) is not None


class TestNonGitContractPreserved:
    def test_plain_folder_still_reports_not_indexed(self, tmp_path):
        from lgrep.tools.search_symbols import search_symbols

        plain = tmp_path / "plain"
        plain.mkdir()
        (plain / "auth.py").write_text("def authenticate():\n    return 1\n")

        result = search_symbols("authenticate", str(plain), storage_dir=tmp_path / "store")

        assert "error" in result
        assert "Repository not indexed" in result["error"]

    def test_github_key_still_reports_not_indexed(self, tmp_path):
        from lgrep.tools.search_symbols import search_symbols

        result = search_symbols("f", "github:owner/repo@main", storage_dir=tmp_path / "store")

        assert "error" in result
        assert "Repository not indexed" in result["error"]


class TestPrivateSeed:
    def test_failed_seeded_refresh_publishes_nothing_then_recovers(
        self, split_repo, tmp_path, monkeypatch
    ):
        from lgrep.parser.extractor import SymbolExtractor
        from lgrep.tools._index_bootstrap import ensure_symbol_index
        from lgrep.tools.index_folder import index_folder

        trunk, worktree = split_repo
        store = IndexStore(tmp_path / "store")
        assert "error" not in index_folder(str(trunk), storage_dir=store._dir)
        target = str(worktree.resolve())
        original_extract = SymbolExtractor.extract_full

        def assert_target_unpublished():
            assert store.load(target) is None
            assert not store._index_path(target).exists()
            assert not store._meta_path(target).exists()

        def fail_during_refresh(self, *args, **kwargs):
            assert_target_unpublished()
            raise OSError("seed refresh failed")

        monkeypatch.setattr(SymbolExtractor, "extract_full", fail_during_refresh)
        with pytest.raises(OSError, match="seed refresh failed"):
            ensure_symbol_index(target, store._dir)
        assert_target_unpublished()

        parsed = set()

        def record_parse(self, file_path, *args, **kwargs):
            parsed.add(file_path.name)
            return original_extract(self, file_path, *args, **kwargs)

        monkeypatch.setattr(SymbolExtractor, "extract_full", record_parse)
        assert ensure_symbol_index(target, store._dir)
        # usage.py is identical in the sibling, so only a seeded build skips it.
        assert parsed == {"shared.py", "worktree_only.py"}
        recovered = store.load(target)
        assert recovered is not None and recovered.repo_path == target
        assert "src/worktree_only.py" in recovered.files
        assert "src/trunk_only.py" not in recovered.files

    def test_leftover_sibling_copy_is_refused_and_rebuilt(self, split_repo, tmp_path, monkeypatch):
        from lgrep.parser.extractor import SymbolExtractor
        from lgrep.tools._index_bootstrap import ensure_symbol_index
        from lgrep.tools.index_folder import index_folder

        trunk, worktree = split_repo
        store = IndexStore(tmp_path / "store")
        assert "error" not in index_folder(str(trunk), storage_dir=store._dir)
        target = str(worktree.resolve())
        # An interrupted copy-then-refresh seed leaves the sibling's body
        # under this checkout's key, with a sidecar naming this checkout.
        store._index_path(target).write_bytes(store._index_path(str(trunk.resolve())).read_bytes())
        store._meta_path(target).write_text(json.dumps({"repo_path": target}))

        assert store.load(target) is None
        parsed = set()
        original_extract = SymbolExtractor.extract_full

        def record_parse(self, file_path, *args, **kwargs):
            parsed.add(file_path.name)
            return original_extract(self, file_path, *args, **kwargs)

        monkeypatch.setattr(SymbolExtractor, "extract_full", record_parse)
        assert ensure_symbol_index(target, store._dir)
        # The leftover is newer than the sibling's index but is not the seed.
        assert parsed == {"shared.py", "worktree_only.py"}

        rebuilt = store.load(target)
        assert rebuilt is not None and rebuilt.repo_path == target
        assert "src/worktree_only.py" in rebuilt.files
        assert "src/trunk_only.py" not in rebuilt.files

    def test_truncated_seed_publishes_only_rows_verified_in_this_checkout(self, tmp_path):
        from lgrep.tools._index_bootstrap import ensure_symbol_index
        from lgrep.tools.index_folder import index_folder

        trunk = tmp_path / "trunk"
        trunk.mkdir()
        for i in range(501):
            (trunk / f"mod_{i:03d}.py").write_text(f"def sibling_{i:03d}():\n    pass\n")
        # The walk yields a directory's files before its subdirectories, so
        # this file always comes after the budget is spent.
        (trunk / "pkg").mkdir()
        (trunk / "pkg" / "same.py").write_text("def unchanged():\n    pass\n")
        _git("init", cwd=trunk)
        _commit_all(trunk, "init")
        worktree = tmp_path / "linked"
        _git("worktree", "add", "-b", "linked", str(worktree), cwd=trunk)
        store = IndexStore(tmp_path / "store")
        # Two runs cover the 502 files under the 500-file budget.
        index_folder(str(trunk), storage_dir=store._dir)
        index_folder(str(trunk), storage_dir=store._dir)
        assert len(store.load(str(trunk)).files) == 502
        for i in range(501):
            (worktree / f"mod_{i:03d}.py").write_text(f"def local_{i:03d}():\n    pass\n")

        assert ensure_symbol_index(str(worktree), store._dir)

        index = store.load(str(worktree))
        assert index.walk_truncated is True
        assert len(index.files) == 501
        names = {symbol["name"] for symbol in index.symbols.values()}
        assert "unchanged" in names
        assert not {name for name in names if name.startswith("sibling_")}

    def test_older_format_seed_publishes_no_file_without_its_occurrences(self, tmp_path):
        from lgrep.tools._index_bootstrap import ensure_symbol_index
        from lgrep.tools.index_folder import index_folder

        trunk = tmp_path / "trunk"
        trunk.mkdir()
        for i in range(501):
            (trunk / f"mod_{i:03d}.py").write_text(f"def caller_{i:03d}():\n    return helper()\n")
        _git("init", cwd=trunk)
        _commit_all(trunk, "init")
        worktree = tmp_path / "linked"
        _git("worktree", "add", "-b", "linked", str(worktree), cwd=trunk)
        store = IndexStore(tmp_path / "store")
        # Two runs cover the 501 files under the 500-file budget.
        index_folder(str(trunk), storage_dir=store._dir)
        index_folder(str(trunk), storage_dir=store._dir)
        current = store.load(str(trunk))
        assert len(current.files) == 501
        # Version 2.0 bodies predate occurrence rows.
        store.save(CodeIndex(current.repo_path, current.files, current.symbols, version="2.0"))

        assert ensure_symbol_index(str(worktree), store._dir)

        index = store.load(str(worktree))
        assert index.walk_truncated is True
        assert {row["file_path"] for row in index.occurrences["helper"]} == set(index.files)


class TestSeedScopeRestrictedToCheckoutRoots:
    """A seed is only defined between checkout roots.

    Index file sets are relative to the indexed path, so a subdirectory
    index shares no file scope with a root checkout: seeding across that
    boundary re-parses everything the copy imported.
    """

    def test_checkout_root_detection(self, split_repo):
        from lgrep.tools._index_bootstrap import _is_checkout_root

        trunk, worktree = split_repo
        assert _is_checkout_root(trunk) is True
        assert _is_checkout_root(worktree) is True
        assert _is_checkout_root(trunk / "src") is False

    def test_subdirectory_index_is_not_a_seed_candidate(self, split_repo, tmp_path):
        from lgrep.tools._index_bootstrap import _newest_sibling_index, git_common_dir
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        # The only indexed sibling is a subdirectory of the trunk checkout.
        assert "error" not in index_folder(str(trunk / "src"), storage_dir=store_dir)

        store = IndexStore(store_dir)
        target = str(worktree.resolve())
        assert _newest_sibling_index(store, git_common_dir(worktree), target) is None

        found = search_symbols("worktree_only_symbol", str(worktree), storage_dir=store_dir)

        assert "error" not in found
        assert found["total_matches"] == 1
        # The full-index fallback still answers from the worktree's files.
        store = IndexStore(storage_dir=store_dir)
        index = store.load(str(worktree.resolve()))
        assert index is not None
        assert "src/worktree_only.py" in index.files

    def test_subdirectory_query_does_not_bootstrap(self, split_repo, tmp_path):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        trunk, worktree = split_repo
        store_dir = tmp_path / "store"

        # A checkout-root sibling is indexed, but the queried path is a
        # subdirectory of another checkout of the same repository.
        assert "error" not in index_folder(str(trunk), storage_dir=store_dir)

        subdir = str(worktree / "src")
        found = search_symbols("authenticate", subdir, storage_dir=store_dir)

        assert "error" in found
        assert "Repository not indexed" in found["error"]
        store = IndexStore(storage_dir=store_dir)
        assert store.load(subdir) is None

    def test_bootstrap_call_saves_the_index_once(self, tmp_path, monkeypatch):
        from lgrep.tools.search_symbols import search_symbols

        big = tmp_path / "big"
        (big / "pkg").mkdir(parents=True)
        for i in range(501):
            (big / "pkg" / f"mod_{i:03d}.py").write_text(f"def sym_{i:03d}():\n    return {i}\n")
        _git("init", cwd=big)
        _commit_all(big, "init")
        store_dir = tmp_path / "store"

        saves: list[str] = []
        original_save = IndexStore.save

        def counting_save(self, index):
            saves.append(index.repo_path)
            return original_save(self, index)

        monkeypatch.setattr(IndexStore, "save", counting_save)

        found = search_symbols("sym_007", str(big), storage_dir=store_dir)

        assert "error" not in found
        assert found["total_matches"] >= 1
        # One bootstrap, one save: the freshness gate must not re-save the
        # just-built index on the same call.
        assert saves == [str(big.resolve())]
