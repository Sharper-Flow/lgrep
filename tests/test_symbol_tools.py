"""Contract tests for all 11 new symbol tools.

Tests cover:
- Happy path for each tool
- Missing index error (repo not indexed)
- Invalid repo error
- Plain result field shapes
- search_symbols result field shapes
- get_symbols source retrieval and batch
- get_file_outline structure
- get_repo_outline structure
"""

from __future__ import annotations

import httpx
import pytest

# ── Import contracts ──────────────────────────────────────────────────────────
# Each tool module must be importable from lgrep.tools.*


def test_tools_package_importable():
    import lgrep.tools  # noqa: F401


def test_index_folder_importable():
    from lgrep.tools.index_folder import index_folder  # noqa: F401


def test_index_repo_importable():
    from lgrep.tools.index_repo import index_repo  # noqa: F401


def test_list_repos_importable():
    from lgrep.tools.list_repos import list_repos  # noqa: F401


def test_get_file_tree_importable():
    from lgrep.tools.get_file_tree import get_file_tree  # noqa: F401


def test_get_file_outline_importable():
    from lgrep.tools.get_file_outline import get_file_outline  # noqa: F401


def test_get_repo_outline_importable():
    from lgrep.tools.get_repo_outline import get_repo_outline  # noqa: F401


def test_search_symbols_importable():
    from lgrep.tools.search_symbols import search_symbols  # noqa: F401


def test_search_text_importable():
    from lgrep.tools.search_text import search_text  # noqa: F401


def test_search_references_importable():
    from lgrep.tools.search_references import search_references  # noqa: F401


def test_get_symbols_importable():
    from lgrep.tools.get_symbol import get_symbols  # noqa: F401


def test_invalidate_cache_importable():
    from lgrep.tools.invalidate_cache import invalidate_cache  # noqa: F401


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def tmp_repo(tmp_path):
    """Create a minimal Python repo with one source file."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "auth.py").write_text(
        'def authenticate(user, password):\n    """Authenticate a user."""\n    return True\n\nclass AuthManager:\n    def login(self, user):\n        pass\n'
    )
    (src / "utils.py").write_text("def helper():\n    pass\n")
    return tmp_path


@pytest.fixture
def tmp_store(tmp_path):
    """Return a temp storage dir for IndexStore."""
    return tmp_path / "symbol_store"


# ── index_folder ──────────────────────────────────────────────────────────────


class TestIndexFolder:
    def test_returns_dict(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert isinstance(result, dict)

    def test_returns_plain_result_without_meta(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)

        assert "_meta" not in result

    def test_reports_indexed_files(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert "files_indexed" in result
        assert result["files_indexed"] >= 1

    def test_reports_symbol_count(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert "symbols_indexed" in result
        assert result["symbols_indexed"] >= 1

    def test_invalid_path_returns_error(self, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder("/nonexistent/path/xyz", storage_dir=tmp_store)
        assert "error" in result

    def test_repo_path_in_result(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert "repo_path" in result

    def test_incremental_removes_deleted_files_and_symbols(self, tmp_repo, tmp_store):
        """Deleted files MUST be pruned from the index on incremental re-run.

        Regression for stale-index bug: previously `index_folder` started from
        the existing files/symbols and only added/updated, so deletions never
        propagated and produced stale symbol results.
        """
        from lgrep.storage.index_store import IndexStore
        from lgrep.tools.index_folder import index_folder

        # 1. Initial full index — both files present.
        first = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert first["files_indexed"] >= 2

        store = IndexStore(storage_dir=tmp_store)
        idx = store.load(str(tmp_repo.resolve()))
        assert idx is not None
        assert "src/auth.py" in idx.files
        assert "src/utils.py" in idx.files
        assert any(s.get("file_path") == "src/utils.py" for s in idx.symbols.values())

        # 2. Delete one file from disk between runs.
        (tmp_repo / "src" / "utils.py").unlink()

        # 3. Incremental re-run prunes the deleted file and its symbols.
        second = index_folder(str(tmp_repo), storage_dir=tmp_store, incremental=True)
        assert second.get("files_deleted", 0) == 1

        idx2 = store.load(str(tmp_repo.resolve()))
        assert idx2 is not None
        assert "src/utils.py" not in idx2.files
        assert not any(s.get("file_path") == "src/utils.py" for s in idx2.symbols.values()), (
            "Stale symbols for deleted file must be removed"
        )
        # The surviving file must still be present and queryable.
        assert "src/auth.py" in idx2.files
        assert any(s.get("file_path") == "src/auth.py" for s in idx2.symbols.values())


# ── list_repos ────────────────────────────────────────────────────────────────


class TestListRepos:
    def test_returns_dict(self, tmp_store):
        from lgrep.tools.list_repos import list_repos

        result = list_repos(storage_dir=tmp_store)
        assert isinstance(result, dict)

    def test_has_repos_key(self, tmp_store):
        from lgrep.tools.list_repos import list_repos

        result = list_repos(storage_dir=tmp_store)
        assert "repos" in result

    def test_empty_when_no_index(self, tmp_store):
        from lgrep.tools.list_repos import list_repos

        result = list_repos(storage_dir=tmp_store)
        assert result["repos"] == []

    def test_shows_indexed_repo(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.list_repos import list_repos

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = list_repos(storage_dir=tmp_store)
        assert str(tmp_repo) in result["repos"]


# ── index_repo ────────────────────────────────────────────────────────────────


class TestIndexRepo:
    @pytest.mark.asyncio
    async def test_remote_repo_round_trip_queryable(self, tmp_store, monkeypatch):
        from lgrep.parser.symbols import Symbol
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_repo import index_repo
        from lgrep.tools.invalidate_cache import invalidate_cache
        from lgrep.tools.search_symbols import search_symbols

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                del args, kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                del timeout
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={
                            "truncated": False,
                            "tree": [{"type": "blob", "path": "src/auth.py"}],
                        }
                    )
                return _FakeResponse(content=b"def authenticate(user):\n    return True\n")

        class _FakeTree:
            root_node = object()

        class _FakeParser:
            def parse(self, _content):
                return _FakeTree()

        import httpx
        import tree_sitter_language_pack

        import lgrep.parser.extractor as extractor_mod

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.setattr(tree_sitter_language_pack, "get_parser", lambda _name: _FakeParser())
        monkeypatch.setattr(
            extractor_mod,
            "_extract_symbols_from_tree",
            lambda *_args, **_kwargs: [
                Symbol(
                    id="src/auth.py:function:authenticate",
                    name="authenticate",
                    kind="function",
                    file_path="src/auth.py",
                    start_byte=0,
                    end_byte=24,
                )
            ],
        )

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)
        assert "error" not in result
        assert result["symbols_indexed"] == 1

        repo_key = "github:owner/repo@main"
        search = search_symbols("authenticate", repo_key, storage_dir=tmp_store)
        assert "error" not in search
        assert search["total_matches"] == 1

        symbol_id = search["results"][0]["id"]
        lookup = get_symbols([symbol_id], repo_key, storage_dir=tmp_store)
        assert "error" not in lookup
        assert lookup["symbols"][0]["name"] == "authenticate"

        invalidated = invalidate_cache(repo_key, storage_dir=tmp_store)
        assert invalidated["status"] == "deleted"

    @pytest.mark.asyncio
    async def test_deadline_returns_partial_with_truncated(self, tmp_store, monkeypatch):
        """A fetch loop that cannot finish in the budget returns the partial
        index with truncated=true instead of running until an external
        deadline kills the session."""
        import asyncio

        from lgrep.tools.index_repo import index_repo

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        observed_timeouts = []

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                del args, kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                observed_timeouts.append(timeout)
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={
                            "truncated": False,
                            "tree": [
                                {"type": "blob", "path": f"src/f{i:02d}.py"} for i in range(20)
                            ],
                        }
                    )
                # Honor the per-request timeout like real httpx: when the
                # capped timeout elapses, the fetch fails instead of
                # outliving the budget.
                if timeout is not None and timeout < 0.3:
                    await asyncio.sleep(timeout)
                    raise httpx.ReadTimeout(
                        "simulated budget-capped timeout",
                        request=httpx.Request("GET", url),
                    )
                await asyncio.sleep(0.3)
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        import time

        result = await index_repo(
            "owner/repo", ref="main", storage_dir=tmp_store, deadline=time.monotonic() + 0.05
        )

        assert "error" not in result
        assert result["truncated"] is True
        assert result["truncation_reason"] == "deadline"
        # The per-request timeout never exceeds the remaining budget.
        assert observed_timeouts and all(0 < t <= 0.05 for t in observed_timeouts), (
            observed_timeouts
        )

    @pytest.mark.asyncio
    async def test_index_repo_token_from_env_supplies_header(self, tmp_store, monkeypatch):
        """LGREP_GITHUB_TOKEN supplies the Authorization header when the
        parameter is absent, and wins over GITHUB_TOKEN."""
        from lgrep.tools.index_repo import index_repo

        captured_headers = {}

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                captured_headers.update(kwargs.get("headers") or {})

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={"truncated": False, "tree": [{"type": "blob", "path": "src/a.py"}]}
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.setenv("LGREP_GITHUB_TOKEN", "env-token")
        monkeypatch.setenv("GITHUB_TOKEN", "generic-token")

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)

        assert "error" not in result
        assert captured_headers.get("Authorization") == "token env-token"

    @pytest.mark.asyncio
    async def test_index_repo_param_overrides_env_token(self, tmp_store, monkeypatch):
        from lgrep.tools.index_repo import index_repo

        captured_headers = {}

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                captured_headers.update(kwargs.get("headers") or {})

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={"truncated": False, "tree": [{"type": "blob", "path": "src/a.py"}]}
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.setenv("LGREP_GITHUB_TOKEN", "env-token")

        result = await index_repo(
            "owner/repo", ref="main", storage_dir=tmp_store, github_token="param-token"
        )

        assert "error" not in result
        assert captured_headers.get("Authorization") == "token param-token"

    @pytest.mark.asyncio
    async def test_index_repo_no_token_no_header(self, tmp_store, monkeypatch):
        from lgrep.tools.index_repo import index_repo

        captured_headers = {}

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                captured_headers.update(kwargs.get("headers") or {})

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={"truncated": False, "tree": [{"type": "blob", "path": "src/a.py"}]}
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.delenv("LGREP_GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)

        assert "error" not in result
        assert "Authorization" not in captured_headers

    @pytest.mark.asyncio
    async def test_index_repo_github_token_env_fallback(self, tmp_store, monkeypatch):
        """GITHUB_TOKEN is used when LGREP_GITHUB_TOKEN is absent."""
        from lgrep.tools.index_repo import index_repo

        captured_headers = {}

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                captured_headers.update(kwargs.get("headers") or {})

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={"truncated": False, "tree": [{"type": "blob", "path": "src/a.py"}]}
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.delenv("LGREP_GITHUB_TOKEN", raising=False)
        monkeypatch.setenv("GITHUB_TOKEN", "generic-token")

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)

        assert "error" not in result
        assert captured_headers.get("Authorization") == "token generic-token"

    @pytest.mark.asyncio
    async def test_index_repo_concurrent_fetch_bounded(self, tmp_store, monkeypatch):
        """Content fetches run concurrently under the configured cap and
        every file still lands in the index."""
        import asyncio

        import lgrep.tools.index_repo as index_repo_mod
        from lgrep.tools.index_repo import index_repo

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        in_flight = 0
        max_in_flight = 0

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                del args, kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                nonlocal in_flight, max_in_flight
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={
                            "truncated": False,
                            "tree": [
                                {"type": "blob", "path": f"src/f{i:02d}.py"} for i in range(12)
                            ],
                        }
                    )
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                try:
                    await asyncio.sleep(0.05)
                    return _FakeResponse(content=b"def f():\n    return 1\n")
                finally:
                    in_flight -= 1

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
        monkeypatch.setattr(index_repo_mod, "_FETCH_CONCURRENCY", 4)

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)

        assert "error" not in result
        assert result["files_indexed"] == 12
        assert result["truncated"] is False
        assert 1 <= max_in_flight <= 4, max_in_flight

    @pytest.mark.asyncio
    async def test_max_files_cap_sets_truncated(self, tmp_store, monkeypatch):
        """The max_files cutoff reports truncated=true instead of passing
        silently as a complete index."""

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                del args, kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={
                            "truncated": False,
                            "tree": [
                                {"type": "blob", "path": "src/one.py"},
                                {"type": "blob", "path": "src/two.py"},
                                {"type": "blob", "path": "src/three.py"},
                            ],
                        }
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

        from lgrep.tools.index_repo import index_repo

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store, max_files=1)

        assert "error" not in result
        assert result["files_indexed"] == 1
        assert result["truncated"] is True
        assert result["truncation_reason"] == "max_files"

    @pytest.mark.asyncio
    async def test_complete_index_reports_not_truncated(self, tmp_store, monkeypatch):
        """An index that finishes inside the budget reports truncated=false."""

        class _FakeResponse:
            def __init__(self, *, payload=None, content=b"", status_code=200):
                self._payload = payload
                self.content = content
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        "http error",
                        request=httpx.Request("GET", "https://example.invalid"),
                        response=httpx.Response(self.status_code),
                    )

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                del args, kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            async def get(self, url: str, timeout=None):
                if "git/trees" in url:
                    return _FakeResponse(
                        payload={
                            "truncated": False,
                            "tree": [{"type": "blob", "path": "src/one.py"}],
                        }
                    )
                return _FakeResponse(content=b"def f():\n    return 1\n")

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

        from lgrep.tools.index_repo import index_repo

        result = await index_repo("owner/repo", ref="main", storage_dir=tmp_store)

        assert "error" not in result
        assert result["truncated"] is False
        assert result["truncation_reason"] is None


# ── get_file_tree ─────────────────────────────────────────────────────────────


class TestGetFileTree:
    def test_returns_dict(self, tmp_repo):
        from lgrep.tools.get_file_tree import get_file_tree

        result = get_file_tree(str(tmp_repo))
        assert isinstance(result, dict)

    def test_has_files_key(self, tmp_repo):
        from lgrep.tools.get_file_tree import get_file_tree

        result = get_file_tree(str(tmp_repo))
        assert "files" in result

    def test_files_is_list(self, tmp_repo):
        from lgrep.tools.get_file_tree import get_file_tree

        result = get_file_tree(str(tmp_repo))
        assert isinstance(result["files"], list)

    def test_finds_python_files(self, tmp_repo):
        from lgrep.tools.get_file_tree import get_file_tree

        result = get_file_tree(str(tmp_repo))
        # Should find at least the .py files we created
        assert any(f.endswith(".py") for f in result["files"])

    def test_invalid_path_returns_error(self):
        from lgrep.tools.get_file_tree import get_file_tree

        result = get_file_tree("/nonexistent/path/xyz")
        assert "error" in result


# ── get_file_outline ──────────────────────────────────────────────────────────


class TestGetFileOutline:
    def test_returns_dict(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        assert isinstance(result, dict)

    def test_has_symbols_key(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        assert "symbols" in result

    def test_symbols_is_list(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        assert isinstance(result["symbols"], list)

    def test_finds_function(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        names = [s["name"] for s in result["symbols"]]
        assert "authenticate" in names

    def test_finds_class(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        names = [s["name"] for s in result["symbols"]]
        assert "AuthManager" in names

    def test_symbol_has_required_fields(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline(str(tmp_repo / "src" / "auth.py"))
        sym = result["symbols"][0]
        assert "id" in sym
        assert "name" in sym
        assert "kind" in sym

    def test_invalid_path_returns_error(self):
        from lgrep.tools.get_file_outline import get_file_outline

        result = get_file_outline("/nonexistent/file.py")
        assert "error" in result

    def test_duplicate_method_names_get_unique_ids(self, tmp_repo):
        from lgrep.tools.get_file_outline import get_file_outline

        dupes = tmp_repo / "src" / "dupes.py"
        dupes.write_text(
            """
class A:
    def run(self):
        pass

class B:
    def run(self):
        pass
"""
        )

        result = get_file_outline(str(dupes), repo_root=str(tmp_repo))
        run_ids = [s["id"] for s in result["symbols"] if s.get("name") == "run"]
        assert len(run_ids) == 2
        assert len(set(run_ids)) == 2


# ── get_repo_outline ──────────────────────────────────────────────────────────


class TestGetRepoOutline:
    def test_returns_dict(self, tmp_repo):
        from lgrep.tools.get_repo_outline import get_repo_outline

        result = get_repo_outline(str(tmp_repo))
        assert isinstance(result, dict)

    def test_has_files_key(self, tmp_repo):
        from lgrep.tools.get_repo_outline import get_repo_outline

        result = get_repo_outline(str(tmp_repo))
        assert "files" in result

    def test_has_total_symbols(self, tmp_repo):
        from lgrep.tools.get_repo_outline import get_repo_outline

        result = get_repo_outline(str(tmp_repo))
        assert "total_symbols" in result
        assert result["total_symbols"] >= 1

    def test_invalid_path_returns_error(self):
        from lgrep.tools.get_repo_outline import get_repo_outline

        result = get_repo_outline("/nonexistent/path/xyz")
        assert "error" in result


# ── search_symbols ────────────────────────────────────────────────────────────


class TestSearchSymbolsFreshness:
    """The index must not be known-behind the working tree when it answers."""

    def _index(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder

        result = index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert "error" not in result

    def test_search_symbols_finds_new_file_without_explicit_reindex(self, tmp_repo, tmp_store):
        from lgrep.tools.search_symbols import search_symbols

        self._index(tmp_repo, tmp_store)

        (tmp_repo / "src" / "newmod.py").write_text("def brand_new_symbol():\n    return 42\n")

        result = search_symbols("brand_new_symbol", str(tmp_repo), storage_dir=tmp_store)

        assert "error" not in result
        assert result["total_matches"] == 1
        assert result["index_refreshed"] is True

    def test_search_symbols_detects_modified_file(self, tmp_repo, tmp_store):
        import os
        import time

        from lgrep.tools.search_symbols import search_symbols

        self._index(tmp_repo, tmp_store)

        target = tmp_repo / "src" / "utils.py"
        target.write_text("def helper():\n    pass\n\n\ndef second_helper():\n    pass\n")
        # Same file set, changed content: only the mtime branch can fire.
        os.utime(target, (time.time() + 100, time.time() + 100))

        result = search_symbols("second_helper", str(tmp_repo), storage_dir=tmp_store)

        assert "error" not in result
        assert result["total_matches"] == 1
        assert result["index_refreshed"] is True

    def test_search_symbols_drops_deleted_file_symbols(self, tmp_repo, tmp_store):
        from lgrep.tools.search_symbols import search_symbols

        self._index(tmp_repo, tmp_store)
        assert search_symbols("helper", str(tmp_repo), storage_dir=tmp_store)["total_matches"] == 1

        (tmp_repo / "src" / "utils.py").unlink()

        result = search_symbols("helper", str(tmp_repo), storage_dir=tmp_store)

        assert "error" not in result
        assert result["total_matches"] == 0
        assert result["index_refreshed"] is True

    def test_search_symbols_fresh_index_no_refresh(self, tmp_repo, tmp_store):
        from lgrep.tools.search_symbols import search_symbols

        self._index(tmp_repo, tmp_store)

        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)

        assert "error" not in result
        assert result["total_matches"] >= 1
        assert result["index_refreshed"] is False

    def test_search_symbols_auto_refresh_disabled(self, tmp_repo, tmp_store, monkeypatch):
        from lgrep.tools.search_symbols import search_symbols

        monkeypatch.setenv("LGREP_AUTO_REFRESH", "0")
        self._index(tmp_repo, tmp_store)

        (tmp_repo / "src" / "newmod.py").write_text("def brand_new_symbol():\n    return 42\n")

        result = search_symbols("brand_new_symbol", str(tmp_repo), storage_dir=tmp_store)

        assert "error" not in result
        # Old behavior: the stale index answers, and says it was not refreshed.
        assert result["total_matches"] == 0
        assert result["index_refreshed"] is False


class TestSearchSymbols:
    def test_returns_dict(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)
        assert isinstance(result, dict)

    def test_has_results_key(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)
        assert "results" in result

    def test_finds_matching_symbol(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)
        names = [r["name"] for r in result["results"]]
        assert "authenticate" in names

    def test_result_has_required_fields(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)
        assert len(result["results"]) > 0
        sym = result["results"][0]
        assert "id" in sym
        assert "name" in sym
        assert "kind" in sym
        assert "file_path" in sym

    def test_missing_index_returns_error(self, tmp_repo, tmp_store):
        from lgrep.tools.search_symbols import search_symbols

        result = search_symbols("authenticate", str(tmp_repo), storage_dir=tmp_store)
        assert "error" in result

    def test_no_match_returns_empty_list(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("zzz_no_such_symbol_xyz", str(tmp_repo), storage_dir=tmp_store)
        assert result["results"] == []

    def test_overloaded_symbols_get_unique_ids(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.search_symbols import search_symbols

        py_file = tmp_repo / "src" / "overloads.py"
        py_file.write_text(
            "def parse(value: str):\n    return value\n\ndef parse(value: int):\n    return value\n"
        )

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = search_symbols("parse", str(tmp_repo), storage_dir=tmp_store)
        ids = [row["id"] for row in result["results"] if row.get("name") == "parse"]

        assert len(ids) >= 2
        assert len(set(ids)) == len(ids)


# ── search_text ───────────────────────────────────────────────────────────────


class TestSearchText:
    def test_result_limit_stops_after_first_omitted_match(self, tmp_path, monkeypatch):
        from lgrep.discovery import FileDiscovery
        from lgrep.tools.search_text import search_text

        first = tmp_path / "first.py"
        second = tmp_path / "second.py"
        third = tmp_path / "third.py"
        first.write_text("needle first\n")
        second.write_text("no match\n")
        third.write_text("needle omitted\n")

        def files(_self):
            yield first
            yield second
            yield third
            pytest.fail("search resumed walking after finding an omitted match")

        monkeypatch.setattr(FileDiscovery, "find_files", files)
        result = search_text("needle", str(tmp_path), max_results=1)
        assert [row["line"] for row in result["results"]] == ["needle first"]
        assert result["files_searched"] == 3
        assert result["truncated"] is True
        assert result["truncation_reason"] == "limit"

    @pytest.mark.parametrize("stop", ["deadline", "cancelled"])
    def test_interruption_at_cap_preserves_partial_snapshot(self, tmp_path, monkeypatch, stop):
        import threading

        from lgrep.discovery import FileDiscovery
        from lgrep.tools import search_text as module

        first = tmp_path / "first.py"
        second = tmp_path / "second.py"
        first.write_text("needle first\n")
        second.write_text("needle second\n")
        clock = [0.0]
        event = threading.Event()
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(module, "_file_lists", {})

        def files(_self):
            yield first
            if stop == "deadline":
                clock[0] = 10.0
            else:
                event.set()
            yield second

        monkeypatch.setattr(FileDiscovery, "find_files", files)
        result = module.search_text(
            "needle", str(tmp_path), max_results=1, deadline=5.0, cancel_event=event
        )
        assert [row["line"] for row in result["results"]] == ["needle first"]
        assert result["files_searched"] == 1
        assert result["truncated"] is True
        assert result["truncation_reason"] == stop
        assert module._file_lists == {}

    @pytest.mark.parametrize(("extra", "cached"), [(False, True), (True, False)])
    def test_limit_lookahead_caches_only_exhausted_walk(self, tmp_path, monkeypatch, extra, cached):
        from lgrep.discovery import FileDiscovery
        from lgrep.tools import search_text as module

        first = tmp_path / "first.py"
        second = tmp_path / "second.py"
        first.write_text("needle first\n")
        second.write_text("needle second\n" if extra else "nothing\n")
        monkeypatch.setattr(module, "_file_lists", {})
        monkeypatch.setattr(FileDiscovery, "find_files", lambda self: iter((first, second)))

        result = module.search_text("needle", str(tmp_path), max_results=1)

        assert result["truncated"] is extra
        assert result["truncation_reason"] == ("limit" if extra else "")
        assert result["files_searched"] == 2
        assert (tmp_path.resolve() in module._file_lists) is cached

    def test_deadline_returns_partial_results_without_caching_walk(self, tmp_path, monkeypatch):
        from lgrep.tools import search_text as module

        first = tmp_path / "first.py"
        second = tmp_path / "second.py"
        first.write_text("needle first\n")
        second.write_text("needle second\n")
        clock = [0.0]
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(module, "_file_lists", {})
        from lgrep.discovery import FileDiscovery

        def files(_self):
            yield first
            clock[0] = 10.0
            yield second

        monkeypatch.setattr(FileDiscovery, "find_files", files)
        result = module.search_text("needle", str(tmp_path), deadline=5.0)
        assert result["truncated"] is True
        assert result["truncation_reason"] == "deadline"
        assert result["files_searched"] == 1
        assert [row["line"] for row in result["results"]] == ["needle first"]
        assert module._file_lists == {}

    def test_deadline_after_last_file_is_not_truncation(self, tmp_path, monkeypatch):
        from lgrep.tools import search_text as module

        only = tmp_path / "only.py"
        only.write_text("needle\n")
        clock = [0.0]
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(module, "_file_lists", {})
        from lgrep.discovery import FileDiscovery

        def files(_self):
            yield only
            clock[0] = 10.0

        monkeypatch.setattr(FileDiscovery, "find_files", files)
        result = module.search_text("needle", str(tmp_path), deadline=5.0)
        assert result["truncated"] is False
        assert result["truncation_reason"] == ""
        assert result["files_searched"] == 1
        assert [row["line"] for row in result["results"]] == ["needle"]

    def test_expired_deadline_does_not_start_walk(self, tmp_path, monkeypatch):
        from lgrep.tools import search_text as module

        def unexpected_walk(*args):
            raise AssertionError("walk started after deadline")

        monkeypatch.setattr(module.time, "monotonic", lambda: 10.0)
        monkeypatch.setattr(module, "_source_files", unexpected_walk)
        result = module.search_text("needle", str(tmp_path), deadline=5.0)
        assert result["truncated"] is True
        assert result["truncation_reason"] == "deadline"
        assert result["files_searched"] == 0
        assert result["results"] == []

    def test_cancelled_search_does_not_start_walk(self, tmp_path, monkeypatch):
        import threading

        from lgrep.tools import search_text as module

        def unexpected_walk(*args):
            raise AssertionError("walk started after cancellation")

        monkeypatch.setattr(module, "_source_files", unexpected_walk)
        event = threading.Event()
        event.set()
        result = module.search_text("needle", str(tmp_path), cancel_event=event)
        assert result["truncated"] is True
        assert result["truncation_reason"] == "cancelled"
        assert result["files_searched"] == 0
        assert result["results"] == []

    def test_prefilter_preserves_case_and_line_matches(self, tmp_path):
        from lgrep.tools.search_text import search_text

        (tmp_path / "sample.py").write_text("other\nNEEDLE one\nneedle two\n")
        insensitive = search_text("needle", str(tmp_path))
        sensitive = search_text("needle", str(tmp_path), case_sensitive=True)
        assert [(r["line_number"], r["line"]) for r in insensitive["results"]] == [
            (2, "NEEDLE one"),
            (3, "needle two"),
        ]
        assert [(r["line_number"], r["line"]) for r in sensitive["results"]] == [(3, "needle two")]
        assert insensitive["truncated"] is False

    def test_returns_dict(self, tmp_repo):
        from lgrep.tools.search_text import search_text

        result = search_text("authenticate", str(tmp_repo))
        assert isinstance(result, dict)

    def test_has_results_key(self, tmp_repo):
        from lgrep.tools.search_text import search_text

        result = search_text("authenticate", str(tmp_repo))
        assert "results" in result

    def test_finds_text_match(self, tmp_repo):
        from lgrep.tools.search_text import search_text

        result = search_text("authenticate", str(tmp_repo))
        assert len(result["results"]) > 0

    def test_result_has_file_and_line(self, tmp_repo):
        from lgrep.tools.search_text import search_text

        result = search_text("authenticate", str(tmp_repo))
        r = result["results"][0]
        assert "file_path" in r
        assert "line_number" in r
        assert "line" in r

    def test_reuses_complete_file_list_within_ttl(self, tmp_path, monkeypatch):
        from lgrep.tools import search_text as module

        (tmp_path / "a.py").write_text("needle = 1\n")
        clock = [100.0]
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(module, "_file_lists", {})
        walks = []
        from lgrep.discovery import FileDiscovery

        class CountingDiscovery(FileDiscovery):
            def find_files(self):
                walks.append(self.root_path)
                return super().find_files()

        monkeypatch.setattr("lgrep.discovery.FileDiscovery", CountingDiscovery)

        assert len(module.search_text("needle", str(tmp_path))["results"]) == 1
        (tmp_path / "b.py").write_text("needle = 2\n")
        # Inside the window the cached list stands; b.py is not seen yet.
        clock[0] += module._FILE_LIST_TTL_S - 0.1
        assert len(module.search_text("needle", str(tmp_path))["results"]) == 1
        assert len(walks) == 1
        clock[0] += 0.2
        assert len(module.search_text("needle", str(tmp_path))["results"]) == 2
        assert len(walks) == 2

    def test_early_exit_walk_is_not_cached(self, tmp_path, monkeypatch):
        from lgrep.tools import search_text as module

        for i in range(3):
            (tmp_path / f"f{i}.py").write_text("needle\n")
        monkeypatch.setattr(module, "_file_lists", {})

        assert len(module.search_text("needle", str(tmp_path), max_results=1)["results"]) == 1
        assert module._file_lists == {}
        module.search_text("needle", str(tmp_path))
        assert len(module._file_lists[tmp_path.resolve()][1]) == 3

    def test_no_match_returns_empty_list(self, tmp_repo):
        from lgrep.tools.search_text import search_text

        result = search_text("zzz_no_such_text_xyz", str(tmp_repo))
        assert result["results"] == []

    def test_invalid_path_returns_error(self):
        from lgrep.tools.search_text import search_text

        result = search_text("anything", "/nonexistent/path/xyz")
        assert "error" in result


# ── get_symbols (batch) ───────────────────────────────────────────────────────


class TestGetSymbols:
    def test_returns_dict(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        ids = ["src/auth.py:function:authenticate", "src/auth.py:class:AuthManager"]
        result = get_symbols(ids, str(tmp_repo), storage_dir=tmp_store)
        assert isinstance(result, dict)

    def test_has_symbols_key(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        ids = ["src/auth.py:function:authenticate"]
        result = get_symbols(ids, str(tmp_repo), storage_dir=tmp_store)
        assert "symbols" in result

    def test_returns_multiple_symbols(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        ids = ["src/auth.py:function:authenticate", "src/auth.py:class:AuthManager"]
        result = get_symbols(ids, str(tmp_repo), storage_dir=tmp_store)
        assert len(result["symbols"]) == 2

    def test_missing_index_returns_error(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols

        result = get_symbols(
            ["src/auth.py:function:authenticate"], str(tmp_repo), storage_dir=tmp_store
        )
        assert "error" in result

    def test_symbol_has_source(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        sym_id = "src/auth.py:function:authenticate"
        (symbol,) = get_symbols([sym_id], str(tmp_repo), storage_dir=tmp_store)["symbols"]
        assert "authenticate" in symbol["source"]

    def test_unknown_symbol_returns_entry_error(self, tmp_repo, tmp_store):
        from lgrep.tools.get_symbol import get_symbols
        from lgrep.tools.index_folder import index_folder

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        known = "src/auth.py:function:authenticate"
        unknown = "src/auth.py:function:nonexistent_xyz"
        result = get_symbols([unknown, known], str(tmp_repo), storage_dir=tmp_store)
        assert "error" not in result
        assert result["symbols"][0] == {"id": unknown, "error": "not_found"}
        assert result["symbols"][1]["id"] == known

    def test_github_index_symbol_fetches_source(self, tmp_store, monkeypatch):
        from lgrep.storage.index_store import CodeIndex, IndexStore
        from lgrep.tools.get_symbol import get_symbols

        class _FakeResponse:
            content = b"def authenticate(user):\n    return True\n"

            def raise_for_status(self):
                return None

        import httpx

        monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: _FakeResponse())

        repo_key = "github:owner/repo@main"
        store = IndexStore(storage_dir=tmp_store)
        store.save(
            CodeIndex(
                repo_path=repo_key,
                files={"src/auth.py": "hash"},
                symbols={
                    "src/auth.py:function:authenticate": {
                        "id": "src/auth.py:function:authenticate",
                        "name": "authenticate",
                        "kind": "function",
                        "file_path": "src/auth.py",
                        "start_byte": 0,
                        "end_byte": len(_FakeResponse.content.rstrip()),
                    }
                },
            )
        )

        result = get_symbols(["src/auth.py:function:authenticate"], repo_key, storage_dir=tmp_store)
        assert "error" not in result
        assert result["symbols"][0]["source"] == _FakeResponse.content.decode().rstrip()


# ── invalidate_cache ──────────────────────────────────────────────────────────


class TestInvalidateCache:
    def test_returns_dict(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.invalidate_cache import invalidate_cache

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = invalidate_cache(str(tmp_repo), storage_dir=tmp_store)
        assert isinstance(result, dict)

    def test_has_status_key(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.invalidate_cache import invalidate_cache

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        result = invalidate_cache(str(tmp_repo), storage_dir=tmp_store)
        assert "status" in result

    def test_removes_index(self, tmp_repo, tmp_store):
        from lgrep.tools.index_folder import index_folder
        from lgrep.tools.invalidate_cache import invalidate_cache
        from lgrep.tools.list_repos import list_repos

        index_folder(str(tmp_repo), storage_dir=tmp_store)
        assert str(tmp_repo) in list_repos(storage_dir=tmp_store)["repos"]

        invalidate_cache(str(tmp_repo), storage_dir=tmp_store)
        assert str(tmp_repo) not in list_repos(storage_dir=tmp_store)["repos"]

    def test_nonexistent_repo_returns_ok(self, tmp_store):
        from lgrep.tools.invalidate_cache import invalidate_cache

        # Invalidating a non-indexed repo should not error
        result = invalidate_cache("/some/path/not/indexed", storage_dir=tmp_store)
        assert "error" not in result or result.get("status") == "not_found"
