"""MCP contract tests for all 22 registered tools.

Verifies:
- All tools are registered (5 semantic + 16 symbol/admin + 1 diagnostics)
- Renamed semantic tools preserve response shape
- New symbol/admin tools return valid JSON with _meta envelope
- Unknown tool returns structured error (via tool dispatch)
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from lgrep import symbol_worker
from lgrep.server import LgrepContext, mcp, tools_symbols
from lgrep.server.arguments import SYNONYMS, TOOL_SYNONYMS, WRONG_TOOL_HINTS
from lgrep.symbol_worker import InProcessSymbolWorker
from tests.test_explicit_symbol_jobs import context, settled


@pytest.fixture
def explicit_ctx():
    app = LgrepContext(transport="stdio")
    try:
        yield context(app)
    finally:
        app.runtime.shutdown()


# ── Tool registration ─────────────────────────────────────────────────────────

EXPECTED_SEMANTIC_TOOLS = {
    "search_semantic",
    "index_semantic",
    "status_semantic",
}

EXPECTED_SYMBOL_TOOLS = {
    "index_symbols_folder",
    "index_symbols_repo",
    "get_symbol_index_job",
    "list_repos",
    "get_file_tree",
    "get_file_outline",
    "get_repo_outline",
    "search_symbols",
    "search_text",
    "search_references",
    "get_symbols",
    "invalidate_cache",
    "prune_orphans",
    "prune_symbols",
    "invalidate_worktree_cache",
}

EXPECTED_DIAGNOSTICS_TOOLS = {
    "lgrep_diagnostics",
}

ALL_EXPECTED_TOOLS = EXPECTED_SEMANTIC_TOOLS | EXPECTED_SYMBOL_TOOLS | EXPECTED_DIAGNOSTICS_TOOLS


def _get_registered_tool_names() -> set[str]:
    """Return the set of tool names registered in the MCP server."""
    return {t.name for t in mcp._tool_manager.list_tools()}


class TestToolRegistration:
    def test_all_22_tools_registered(self):
        registered = _get_registered_tool_names()
        assert registered == ALL_EXPECTED_TOOLS, (
            f"Missing: {ALL_EXPECTED_TOOLS - registered}\nExtra: {registered - ALL_EXPECTED_TOOLS}"
        )

    def test_semantic_tools_registered(self):
        registered = _get_registered_tool_names()
        for tool in EXPECTED_SEMANTIC_TOOLS:
            assert tool in registered, f"Missing semantic tool: {tool}"

    def test_symbol_tools_registered(self):
        registered = _get_registered_tool_names()
        for tool in EXPECTED_SYMBOL_TOOLS:
            assert tool in registered, f"Missing symbol tool: {tool}"

    def test_no_old_tool_names(self):
        """Old tool names (without _semantic suffix) must not be registered."""
        registered = _get_registered_tool_names()
        old_names = {"search", "index", "status", "watch_start", "watch_stop"}
        for old in old_names:
            assert old not in registered, f"Old tool name still registered: {old}"


# ── Symbol tool response shapes ───────────────────────────────────────────────


class TestSymbolToolResponses:
    """Verify symbol tools return valid JSON with _meta envelope."""

    def _get_tool_fn(self, name: str):
        """Get the tool function by name."""
        for t in mcp._tool_manager.list_tools():
            if t.name == name:
                return t.fn
        raise KeyError(f"Tool not found: {name}")

    @pytest.mark.asyncio
    async def test_index_symbols_folder_returns_json_with_meta(
        self, tmp_path, monkeypatch, explicit_ctx
    ):
        from lgrep.storage import index_store

        monkeypatch.setattr(index_store, "DEFAULT_SYMBOLS_DIR", tmp_path / "symbols")
        fn = self._get_tool_fn("index_symbols_folder")
        # Create a minimal Python file
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        result = await fn(path=str(tmp_path), ctx=explicit_ctx)
        data = result
        assert "_meta" in data
        assert "timing_ms" in data["_meta"]
        assert "files_indexed" not in data
        final = await settled(explicit_ctx.request_context.lifespan_context.runtime, data["job_id"])
        assert final["state"] == "completed"
        assert final["result"]["files_deleted"] == 0
        assert final["result"]["occurrences_indexed"] == 0

    @pytest.mark.asyncio
    async def test_list_repos_returns_json_with_meta(self, tmp_path, monkeypatch):
        # list_repos() backfills sidecars on read, so it is no longer
        # side-effect-free: without this patch the test would write into the
        # REAL default symbol store (~/.cache/lgrep/symbols).
        from lgrep.storage import index_store as index_store_mod

        monkeypatch.setattr(index_store_mod, "DEFAULT_SYMBOLS_DIR", tmp_path / "symbols")
        fn = self._get_tool_fn("list_repos")
        result = await fn()
        data = result
        assert "_meta" in data
        assert "repos" in data

    @pytest.mark.asyncio
    async def test_get_file_tree_returns_json_with_meta(self, tmp_path):
        fn = self._get_tool_fn("get_file_tree")
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        result = await fn(path=str(tmp_path))
        data = result
        assert "_meta" in data
        assert "files" in data

    @pytest.mark.asyncio
    async def test_get_file_tree_meta_reports_handler_duration(self, tmp_path, monkeypatch):
        import time

        import lgrep.server.tools_symbols as symbols_module

        def slow_get_file_tree(path, max_files=500):
            time.sleep(0.02)
            return {"repo_path": str(path), "files": [], "total_files": 0}

        monkeypatch.setattr(symbols_module, "_get_file_tree", slow_get_file_tree)
        fn = self._get_tool_fn("get_file_tree")

        result = await fn(path=str(tmp_path))

        assert result["_meta"]["timing_ms"] >= 10

    @pytest.mark.asyncio
    async def test_get_file_outline_returns_json_with_meta(self, tmp_path):
        fn = self._get_tool_fn("get_file_outline")
        f = tmp_path / "hello.py"
        f.write_text("def greet(): pass\n")
        result = await fn(path=str(f))
        data = result
        assert "_meta" in data
        assert "symbols" in data

    @pytest.mark.asyncio
    async def test_get_repo_outline_returns_json_with_meta(self, tmp_path):
        fn = self._get_tool_fn("get_repo_outline")
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        result = await fn(path=str(tmp_path))
        data = result
        assert "_meta" in data
        assert "files" in data
        # Contract: files is list of FileOutline dicts, not list of strings
        assert isinstance(data["files"], list)
        if len(data["files"]) > 0:
            entry = data["files"][0]
            assert isinstance(entry, dict), f"Expected dict, got {type(entry)}"
            assert "file_path" in entry
            assert "symbols" in entry
            assert "symbol_count" in entry

    @pytest.mark.asyncio
    async def test_search_symbols_missing_index_returns_error(self, tmp_path):
        fn = self._get_tool_fn("search_symbols")
        result = await fn(query="greet", path=str(tmp_path))
        data = result
        assert "error" in data

    @pytest.mark.asyncio
    async def test_search_text_returns_json_with_meta(self, tmp_path):
        fn = self._get_tool_fn("search_text")
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        result = await fn(query="greet", path=str(tmp_path))
        data = result
        assert "_meta" in data
        assert "results" in data
        assert data["limit"] == 50
        assert data["error"] == ""
        assert data["truncated"] is False
        assert data["truncation_reason"] == ""
        assert data["files_searched"] == 1

    @pytest.mark.asyncio
    async def test_search_text_missing_path_returns_structured_error(self, tmp_path):
        fn = self._get_tool_fn("search_text")
        result = await fn(query="greet", path=str(tmp_path / "missing"))
        assert "error" in result
        assert result["results"] == []
        assert result["limit"] == 50
        assert result["truncation_reason"] == ""
        assert result["files_searched"] == 0

    @pytest.mark.asyncio
    async def test_search_text_uses_runtime_supervisor_when_context_available(self, tmp_path):
        fn = self._get_tool_fn("search_text")
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        calls = []

        class RuntimeStub:
            async def run_blocking(
                self,
                kind,
                caller,
                project,
                fn_to_run,
                *args,
                lane="query",
                cancel_event=None,
                **kwargs,
            ):
                calls.append(
                    {
                        "kind": kind,
                        "caller": caller,
                        "project": project,
                    }
                )
                return fn_to_run(*args, **kwargs)

        ctx = SimpleNamespace(
            request_context=SimpleNamespace(lifespan_context=SimpleNamespace(runtime=RuntimeStub()))
        )

        result = await fn(query="greet", path=str(tmp_path), ctx=ctx)

        assert result["results"]
        assert calls == [
            {
                "kind": "search_text",
                "caller": "search_text",
                "project": str(tmp_path.resolve()),
            }
        ]

    @pytest.mark.asyncio
    async def test_search_text_timeout_keeps_schema_shape(self, monkeypatch):
        import lgrep.server as server_mod

        monkeypatch.setattr(server_mod, "TOOL_TIMEOUT_S", 0)

        result = await server_mod.search_text("needle", "/unused", 7)

        assert result["results"] == []
        assert result["limit"] == 7
        assert result["error"] == ""
        assert result["truncated"] is True
        assert result["truncation_reason"] == "deadline"
        assert result["files_searched"] == 0

    @pytest.mark.asyncio
    async def test_search_text_deadline_returns_partial_results_and_cancels(
        self, tmp_path, monkeypatch
    ):
        from lgrep.discovery import FileDiscovery
        from lgrep.tools import search_text as scan_module

        first = tmp_path / "a.py"
        second = tmp_path / "b.py"
        first.write_text("greet first\n")
        second.write_text("greet second\n")
        monkeypatch.setattr(FileDiscovery, "find_files", lambda self: iter((first, second)))
        loop = asyncio.get_running_loop()
        clock = [loop.time()]
        deadlines = []
        call_at = loop.call_at

        def now():
            return clock[0]

        def track_timer(when, callback, *args, **kwargs):
            deadlines.append(when)
            return call_at(when, callback, *args, **kwargs)

        monkeypatch.setattr(loop, "time", now)
        monkeypatch.setattr(loop, "call_at", track_timer)
        monkeypatch.setattr(tools_symbols, "time", SimpleNamespace(monotonic=now))
        monkeypatch.setattr(scan_module, "time", SimpleNamespace(monotonic=now))
        scanning = asyncio.Event()
        release = threading.Event()
        finished = asyncio.Event()
        seen = {}

        class SlowText(str):
            def splitlines(self, *args, **kwargs):
                loop.call_soon_threadsafe(scanning.set)
                release.wait()
                return super().splitlines(*args, **kwargs)

        read_text = Path.read_text

        def read(self, *args, **kwargs):
            text = read_text(self, *args, **kwargs)
            return SlowText(text) if self == second else text

        monkeypatch.setattr(Path, "read_text", read)

        class StalledRuntime:
            async def run_blocking(self, kind, caller, project, scan, *, cancel_event, lane):
                seen["cancel_event"] = cancel_event

                def run():
                    try:
                        return scan()
                    finally:
                        loop.call_soon_threadsafe(finished.set)

                return await asyncio.to_thread(run)

        ctx = SimpleNamespace(
            request_context=SimpleNamespace(
                lifespan_context=SimpleNamespace(runtime=StalledRuntime())
            )
        )

        tool = mcp._tool_manager.get_tool("search_text")
        call = asyncio.create_task(
            tool.run({"query": "greet", "path": str(tmp_path)}, context=ctx, convert_result=True)
        )
        stalled = asyncio.create_task(scanning.wait())
        try:
            done, _ = await asyncio.wait((call, stalled), return_when=asyncio.FIRST_COMPLETED)
            assert stalled in done, "scan returned before reaching the second file"
            clock[0] = min(deadlines)  # Only the first deadline is due.
            result = _structured_result(await call)
        finally:
            release.set()
            call.cancel()
            stalled.cancel()
            await asyncio.gather(call, stalled, return_exceptions=True)
            if scanning.is_set():
                await finished.wait()

        assert result["error"] == ""
        assert result["truncated"] is True
        assert result["truncation_reason"] == "deadline"
        assert result["files_searched"] == 1
        assert [row["line"] for row in result["results"]] == ["greet first"]
        assert seen["cancel_event"].is_set()

    @pytest.mark.asyncio
    async def test_search_references_missing_index_returns_error(self, tmp_path):
        fn = self._get_tool_fn("search_references")
        result = await fn(query="greet", path=str(tmp_path))
        data = result
        assert "error" in data

    @pytest.mark.asyncio
    async def test_search_references_cancellation_propagates(self):
        import lgrep.server as server_mod

        @server_mod.time_tool
        async def search_references(query="greet", usage_filter="production_first"):
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await search_references(query="greet", usage_filter="tests_only")

    @pytest.mark.asyncio
    async def test_search_references_timeout_keeps_schema_shape(self, monkeypatch):
        import lgrep.server as server_mod

        monkeypatch.setattr(server_mod, "TOOL_TIMEOUT_S", 0.01)

        @server_mod.time_tool
        async def search_references(query="greet", usage_filter="production_first"):
            await asyncio.sleep(0.05)

        result = await search_references(query="greet", usage_filter="tests_only")

        assert result["query"] == "greet"
        assert result["usage_filter"] == "tests_only"
        assert result["total_matches"] == 0
        assert result["production_matches"] == 0
        assert result["test_matches"] == 0
        assert result["returned_production"] == 0
        assert result["returned_tests"] == 0
        assert result["stale_file_count"] == 0
        assert result["results"] == []
        assert result["candidate_names"] == []
        assert result["disclaimer"] == ""
        assert result["_meta"]["tool"] == "search_references"
        assert result["error"].startswith("Operation timed out after")

    @pytest.mark.asyncio
    async def test_search_references_uses_runtime_supervisor_when_context_available(
        self, tmp_path, monkeypatch
    ):
        from lgrep.storage import index_store
        from lgrep.tools.index_folder import index_folder

        monkeypatch.setattr(index_store, "DEFAULT_SYMBOLS_DIR", tmp_path / "symbols")
        (tmp_path / "hello.py").write_text("def greet(): pass\n\ndef main(): greet()\n")
        index_folder(str(tmp_path))
        fn = self._get_tool_fn("search_references")
        calls = []

        class RuntimeStub:
            symbol_worker = InProcessSymbolWorker()

            async def run_blocking(
                self,
                kind,
                caller,
                project,
                fn_to_run,
                *args,
                lane="query",
                start_deadline=None,
                **kwargs,
            ):
                calls.append({"kind": kind, "caller": caller, "project": project, "lane": lane})
                return fn_to_run(*args, **kwargs)

        ctx = SimpleNamespace(
            request_context=SimpleNamespace(lifespan_context=SimpleNamespace(runtime=RuntimeStub()))
        )

        result = await fn(query="greet", path=str(tmp_path), ctx=ctx)

        assert "error" not in result, result
        assert calls == [
            {
                "kind": "search_references",
                "caller": "search_references",
                "project": str(tmp_path.resolve()),
                "lane": "symbol",
            }
        ]

    @pytest.mark.asyncio
    async def test_get_symbols_missing_index_returns_error(self, tmp_path):
        fn = self._get_tool_fn("get_symbols")
        result = await fn(symbol_ids=["hello.py:function:greet"], path=str(tmp_path))
        data = result
        assert "error" in data

    @pytest.mark.asyncio
    async def test_invalidate_cache_returns_json_with_meta(self, tmp_path):
        fn = self._get_tool_fn("invalidate_cache")
        result = await fn(path=str(tmp_path))
        data = result
        assert "_meta" in data
        assert "status" in data

    @pytest.mark.asyncio
    async def test_prune_orphans_registered_as_mcp_tool(self):
        fn = self._get_tool_fn("prune_orphans")
        assert fn is not None

    @pytest.mark.asyncio
    async def test_mcp_prune_orphans_dry_run_default_response_shape(self, tmp_path):
        fn = self._get_tool_fn("prune_orphans")
        result = await fn(dry_run=True)
        assert isinstance(result, dict)
        assert {
            "dry_run",
            "dirs_examined",
            "orphans",
            "skipped_active",
            "deleted_dirs",
            "reclaimed_bytes",
            "failures",
            "_meta",
        } <= set(result.keys())


class TestPruneSymbolsTool:
    """MCP contract and transport-safety tests for prune_symbols."""

    def _get_tool_fn(self, name: str):
        """Get the tool function by name."""
        for t in mcp._tool_manager.list_tools():
            if t.name == name:
                return t.fn
        raise KeyError(f"Tool not found: {name}")

    def _make_context(self, transport: str):
        """Build a fake MCP Context with the given transport kind."""

        class RuntimeStub:
            symbol_worker = InProcessSymbolWorker()

            async def run_blocking(
                self, kind, caller, project, fn_to_run, *args, lane="query", **kwargs
            ):
                return fn_to_run(*args, **kwargs)

        return SimpleNamespace(
            request_context=SimpleNamespace(
                lifespan_context=SimpleNamespace(
                    transport=transport,
                    projects={},
                    runtime=RuntimeStub(),
                )
            )
        )

    @pytest.mark.asyncio
    async def test_prune_symbols_registered_as_mcp_tool(self):
        fn = self._get_tool_fn("prune_symbols")
        assert fn is not None

    @pytest.mark.asyncio
    async def test_mcp_prune_symbols_dry_run_default_response_shape(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LGREP_SYMBOLS_DIR", str(tmp_path))
        fn = self._get_tool_fn("prune_symbols")
        result = await fn()
        assert isinstance(result, dict)
        assert {
            "dry_run",
            "files_examined",
            "stale_indexes",
            "skipped_active",
            "deleted_files",
            "reclaimed_bytes",
            "failures",
            "_meta",
        } <= set(result.keys())
        assert result["dry_run"] is True

    @pytest.mark.asyncio
    async def test_mcp_prune_symbols_stdio_alone_does_not_authorize(self, tmp_path, monkeypatch):
        """Stdio is not evidence of a single local caller once a proxy fronts it.

        Vision runs lgrep as a stdio subprocess behind a shared, unauthenticated
        HTTP port, so the destructive run needs the explicit server-side grant.
        """
        monkeypatch.setenv("LGREP_SYMBOLS_DIR", str(tmp_path))
        monkeypatch.delenv("LGREP_ALLOW_DESTRUCTIVE_MCP", raising=False)
        fn = self._get_tool_fn("prune_symbols")
        ctx = self._make_context("stdio")
        result = await fn(dry_run=False, ctx=ctx)
        assert result["dry_run"] is True
        assert "LGREP_ALLOW_DESTRUCTIVE_MCP" in result["refused_reason"]

    @pytest.mark.asyncio
    async def test_mcp_prune_symbols_honors_dry_run_false_with_grant(self, tmp_path, monkeypatch):
        """With the explicit grant, the caller's destructive request is honoured."""
        monkeypatch.setenv("LGREP_SYMBOLS_DIR", str(tmp_path))
        monkeypatch.setenv("LGREP_ALLOW_DESTRUCTIVE_MCP", "1")
        fn = self._get_tool_fn("prune_symbols")
        ctx = self._make_context("stdio")
        result = await fn(dry_run=False, ctx=ctx)
        assert result["dry_run"] is False

    @pytest.mark.asyncio
    async def test_mcp_prune_symbols_without_grant_coerces_dry_run_true(
        self, tmp_path, monkeypatch
    ):
        """Coercion is grant-based, not transport-based.

        The streamable-http transport here is incidental: the same request would
        also be refused on stdio, and would be honoured on either transport once
        the grant is set.
        """
        monkeypatch.setenv("LGREP_SYMBOLS_DIR", str(tmp_path))
        monkeypatch.delenv("LGREP_ALLOW_DESTRUCTIVE_MCP", raising=False)
        fn = self._get_tool_fn("prune_symbols")
        ctx = self._make_context("streamable-http")
        result = await fn(dry_run=False, ctx=ctx)
        assert result["dry_run"] is True


# ── Wrapper bad-input contract ────────────────────────────────────────────────

MISSING_DIR = "/nonexistent/lgrep-wrapper-contract-dir"
MISSING_FILE = "/nonexistent/lgrep-wrapper-contract-dir/absent.py"
LOCAL_PATH_FOR_REPO_TOOL = "/nonexistent/lgrep-wrapper-contract-local/repo"


class TestWrapperBadInputPerTool:
    """A bad input returns a ToolError dict from every repaired wrapper.

    Covers check:pytest/wrapper-bad-input-per-tool: each wrapper that reads
    helper success keys returns the helper's error instead of raising KeyError
    when the helper reports an error.
    """

    def _get_tool_fn(self, name: str):
        """Get the tool function by name."""
        for t in mcp._tool_manager.list_tools():
            if t.name == name:
                return t.fn
        raise KeyError(f"Tool not found: {name}")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool_name", "arguments"),
        [
            ("index_symbols_folder", {"path": MISSING_DIR}),
            ("index_symbols_repo", {"repo": LOCAL_PATH_FOR_REPO_TOOL}),
            ("get_file_tree", {"path": MISSING_DIR}),
            ("get_file_outline", {"path": MISSING_FILE}),
            ("get_repo_outline", {"path": MISSING_DIR}),
        ],
    )
    async def test_bad_input_returns_tool_error_not_keyerror(
        self, tool_name, arguments, explicit_ctx
    ):
        fn = self._get_tool_fn(tool_name)
        if tool_name in {"index_symbols_folder", "index_symbols_repo"}:
            result = await fn(**arguments, ctx=explicit_ctx)
            if "job_id" in result:
                result = await settled(
                    explicit_ctx.request_context.lifespan_context.runtime, result["job_id"]
                )
                assert result["state"] == "failed" and result["result"] is None
                result = {"error": result["error"]}
        else:
            result = await fn(**arguments)
        assert isinstance(result, dict), (
            f"{tool_name} returned {type(result).__name__}, expected a ToolError dict"
        )
        assert set(result) == {"error"}, f"{tool_name} returned non-error dict: {result}"
        assert isinstance(result["error"], str)
        assert result["error"], f"{tool_name} returned an empty error message"

    @pytest.mark.asyncio
    async def test_get_file_outline_directory_is_not_a_file(self, tmp_path):
        """A directory reports 'not a file'; a missing path reports 'does not exist'."""
        fn = self._get_tool_fn("get_file_outline")
        directory_result = await fn(path=str(tmp_path))
        missing_result = await fn(path=str(tmp_path / "absent.py"))
        assert "error" in directory_result
        assert "not a file" in directory_result["error"]
        assert "error" in missing_result
        assert "does not exist" in missing_result["error"]
        assert directory_result["error"] != missing_result["error"]

    @pytest.mark.asyncio
    async def test_index_symbols_repo_local_path_names_folder_tool(self, explicit_ctx):
        """An owner/name format error for a local path points at index_symbols_folder."""
        fn = self._get_tool_fn("index_symbols_repo")
        local_path_result = await fn(repo=LOCAL_PATH_FOR_REPO_TOOL, ctx=explicit_ctx)
        assert "error" in local_path_result
        assert "index_symbols_folder" in local_path_result["error"]
        malformed_result = await fn(repo="notowner/name/extra", ctx=explicit_ctx)
        assert "error" in malformed_result
        assert "index_symbols_folder" not in malformed_result["error"]


class TestEverySymbolToolPassesHelperError:
    """Every registered symbol tool returns its helper's error message.

    Covers check:pytest/every-symbol-tool-passes-helper-error. The tool list
    comes from the MCP registry, and every lgrep.tools helper the module or the
    symbol worker's operations call is stubbed to report an error, so a symbol
    tool added later is covered without editing this test.
    """

    STUB_ERROR = "stub helper error"

    # Helpers of these tools have no error branch, so there is no error to pass on.
    NO_HELPER_ERROR = {"list_repos", "invalidate_cache", "get_symbol_index_job"}

    @staticmethod
    def _symbol_tools():
        return sorted(
            (
                t
                for t in mcp._tool_manager.list_tools()
                if t.fn.__module__ == tools_symbols.__name__
            ),
            key=lambda t: t.name,
        )

    @classmethod
    def _stub_helpers(cls, monkeypatch):
        def sync_stub(*_args, **_kwargs):
            return {"error": cls.STUB_ERROR}

        async def async_stub(*_args, **_kwargs):
            return {"error": cls.STUB_ERROR}

        stubbed = 0
        for name, value in vars(tools_symbols).items():
            if (
                name.startswith("_")
                and inspect.isfunction(value)
                and value.__module__.startswith("lgrep.tools.")
            ):
                stub = async_stub if inspect.iscoroutinefunction(value) else sync_stub
                monkeypatch.setattr(tools_symbols, name, stub)
                stubbed += 1
        assert stubbed, "no lgrep.tools helpers found in tools_symbols"
        worker_helpers = [
            *symbol_worker._QUERIES.values(),
            ("lgrep.tools.index_folder", "index_folder"),
            ("lgrep.tools.index_repo", "index_repo"),
        ]
        for module, name in worker_helpers:
            value = getattr(importlib.import_module(module), name)
            stub = async_stub if inspect.iscoroutinefunction(value) else sync_stub
            monkeypatch.setattr(f"{module}.{name}", stub)

    @staticmethod
    def _arguments(tool) -> dict:
        arguments = {}
        for name, prop in tool.parameters.get("properties", {}).items():
            if name not in tool.parameters.get("required", []):
                continue
            if prop.get("type") == "array":
                arguments[name] = ["src/absent.py:function:absent"]
            elif name == "repo":
                arguments[name] = "owner/name"
            else:
                arguments[name] = "/nonexistent/lgrep-guard"
        return arguments

    def test_registry_finds_the_symbol_tools(self):
        names = {t.name for t in self._symbol_tools()}
        assert names <= EXPECTED_SYMBOL_TOOLS
        assert {"get_file_tree", "get_file_outline", "search_symbols"} <= names

    @pytest.mark.asyncio
    async def test_every_symbol_tool_returns_helper_error(self, monkeypatch, explicit_ctx):
        self._stub_helpers(monkeypatch)
        failures = []
        for tool in self._symbol_tools():
            if tool.name in self.NO_HELPER_ERROR:
                continue
            try:
                if tool.name in {"index_symbols_folder", "index_symbols_repo"}:
                    submitted = await tool.fn(**self._arguments(tool), ctx=explicit_ctx)
                    result = await settled(
                        explicit_ctx.request_context.lifespan_context.runtime, submitted["job_id"]
                    )
                    assert result["state"] == "failed"
                else:
                    result = await tool.fn(**self._arguments(tool))
            except Exception as exc:  # noqa: BLE001 - each failure is reported below
                failures.append(f"{tool.name}: raised {type(exc).__name__}: {exc}")
                continue
            if not isinstance(result, dict) or result.get("error") != self.STUB_ERROR:
                failures.append(f"{tool.name}: returned {result!r}")
        assert not failures, "\n".join(failures)


# ── Argument normalization seam (call_tool) ───────────────────────────────────


def _structured_result(call_result):
    """Return the structured dict from a FastMCP call_tool result.

    Single-model tools return the dict itself; union-return tools wrap it
    as ``{"result": ...}`` under the MCP union output schema.
    """
    structured = call_result[1] if isinstance(call_result, tuple) else call_result
    if set(structured) == {"result"}:
        return structured["result"]
    return structured


@pytest.fixture
def offline_runtime_ctx(monkeypatch):
    """Give call_tool a ctx whose runtime runs work inline.

    Outside a request, FastMCP injects a Context whose request_context
    raises. Tools under test declare ``ctx``, so the seam test swaps in a
    fake context whose runtime executes the helper in the caller's loop.
    """

    class RuntimeStub:
        async def run_blocking(
            self, kind, caller, project, fn_to_run, *args, lane="query", **kwargs
        ):
            return fn_to_run(*args, **kwargs)

    fake_ctx = SimpleNamespace(
        request_context=SimpleNamespace(lifespan_context=SimpleNamespace(runtime=RuntimeStub()))
    )
    monkeypatch.setattr(mcp, "get_context", lambda: fake_ctx)
    return fake_ctx


class TestUnknownArgumentRefused:
    """Every registered tool refuses an undeclared argument at call_tool.

    Covers check:pytest/every-tool-refuses-undeclared-argument. The refusal
    names the tool, the rejected argument, and the declared arguments; the
    wrong-tool calls name the tool to call and the argument it declares.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool_name", sorted(ALL_EXPECTED_TOOLS))
    async def test_every_tool_refuses_undeclared_argument(self, tool_name):
        undeclared = "lgrep_undeclared_probe_argument"
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool(tool_name, {undeclared: 1})
        # Pydantic's "Field required" error echoes the input dict, so matching
        # the bare names would pass without the seam; match the refusal text.
        message = str(excinfo.value)
        assert f"Unknown argument '{undeclared}' for tool '{tool_name}'." in message

    @pytest.mark.asyncio
    async def test_refusal_names_the_declared_arguments(self):
        tool = mcp._tool_manager.get_tool("search_text")
        declared = set(tool.parameters.get("properties", {}))
        assert declared
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool("search_text", {"file_pattern": "*.py"})
        for argument in declared:
            assert argument in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_search_references_symbol_id_names_get_symbols(self):
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool(
                "search_references",
                {"query": "absent", "path": "/tmp", "symbol_id": "a.py:function:absent"},
            )
        assert "Use tool 'get_symbols' with argument 'symbol_ids'." in str(excinfo.value)

    def test_wrong_tool_hints_name_a_declared_argument(self):
        for (tool, argument), (target, target_argument) in WRONG_TOOL_HINTS.items():
            declared = mcp._tool_manager.get_tool(target).parameters.get("properties", {})
            assert target_argument in declared, (tool, argument, target)

    @pytest.mark.asyncio
    async def test_index_symbols_repo_path_names_index_symbols_folder(self):
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool("index_symbols_repo", {"repo": "owner/name", "path": "/tmp"})
        assert "index_symbols_folder" in str(excinfo.value)


class TestSearchTextLimitCoverage:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("limit", "count", "truncated"),
        [(4, 3, False), (3, 3, False), (2, 2, True), (0, 0, True), (-1, 0, True)],
    )
    async def test_search_text_limit_coverage_in_structured_output(
        self, tmp_path, offline_runtime_ctx, limit, count, truncated
    ):
        source = tmp_path / "hello.py"
        source.write_text("greet one\ngreet two\ngreet three\n")
        data = _structured_result(
            await mcp.call_tool(
                "search_text", {"query": "greet", "path": str(source), "limit": limit}
            )
        )
        assert [row["line_number"] for row in data["results"]] == list(range(1, count + 1))
        assert data["limit"] == limit
        assert data["files_searched"] == 1
        assert data["truncated"] is truncated
        assert data["truncation_reason"] == ("limit" if truncated else "")


class TestSynonymReachesCanonicalArgument:
    """Fixed synonyms rename to the canonical argument before validation.

    Covers check:pytest/synonym-reaches-canonical-argument. A synonym applies
    only when the tool declares the canonical name and the caller did not
    send both spellings.
    """

    @pytest.mark.asyncio
    async def test_max_results_reaches_limit(self, tmp_path, offline_runtime_ctx):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool(
                "search_text", {"query": "greet", "path": str(tmp_path), "max_results": 3}
            )
        )
        assert data["limit"] == 3
        assert "max_results" not in data

    @pytest.mark.asyncio
    async def test_camel_case_max_results_reaches_limit(self, tmp_path, offline_runtime_ctx):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool(
                "search_text", {"query": "greet", "path": str(tmp_path), "maxResults": 2}
            )
        )
        assert data["limit"] == 2

    @pytest.mark.asyncio
    async def test_pattern_reaches_query_on_search_text(self, tmp_path, offline_runtime_ctx):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool("search_text", {"pattern": "greet", "path": str(tmp_path)})
        )
        assert [match["line"] for match in data["results"]] == ["def greet(): pass"]

    @pytest.mark.asyncio
    async def test_symbol_reaches_query_on_search_text(self, tmp_path, offline_runtime_ctx):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool("search_text", {"symbol": "greet", "path": str(tmp_path)})
        )
        assert data["results"]

    @pytest.mark.asyncio
    async def test_file_path_reaches_path_on_get_file_tree(self, tmp_path):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool("get_file_tree", {"file_path": str(tmp_path)})
        )
        assert data["files"] == ["hello.py"]

    @pytest.mark.asyncio
    async def test_folder_reaches_path_on_get_repo_outline(self, tmp_path):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        data = _structured_result(
            await mcp.call_tool("get_repo_outline", {"folder": str(tmp_path)})
        )
        assert data["total_files"] == 1

    @pytest.mark.asyncio
    async def test_synonym_refused_when_canonical_also_sent(self, tmp_path):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool(
                "search_text",
                {"query": "greet", "path": str(tmp_path), "limit": 5, "max_results": 99},
            )
        assert "max_results" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_pattern_refused_on_tools_other_than_search_text(self, tmp_path):
        (tmp_path / "hello.py").write_text("def greet(): pass\n")
        with pytest.raises(ToolError) as excinfo:
            await mcp.call_tool("get_file_tree", {"path": str(tmp_path), "pattern": "*.py"})
        assert "Unknown argument 'pattern' for tool 'get_file_tree'." in str(excinfo.value)


class TestRegistryOneNamePerConcept:
    """The registry declares exactly one name per argument concept.

    Covers check:pytest/registry-one-name-per-concept. No declared argument
    is a synonym spelling, and each concept family appears at most once per
    tool, under its canonical name.
    """

    CONCEPT_FAMILIES = {
        "limit": {"limit", "max_results", "maxResults", "m"},
        "query": {"query", "q", "symbol", "symbol_name", "pattern"},
        "path": {"path", "file_path", "file", "folder"},
    }

    @staticmethod
    def _tools() -> dict:
        return {t.name: t for t in mcp._tool_manager.list_tools()}

    def test_no_declared_argument_is_a_synonym(self):
        for name, tool in self._tools().items():
            declared = set(tool.parameters.get("properties", {}))
            overlap = (declared & set(SYNONYMS)) | {
                argument for argument in declared if (name, argument) in TOOL_SYNONYMS
            }
            assert not overlap, f"{name} declares synonym spellings: {sorted(overlap)}"

    def test_each_concept_declares_only_the_canonical_name(self):
        for name, tool in self._tools().items():
            declared = set(tool.parameters.get("properties", {}))
            for canonical, family in self.CONCEPT_FAMILIES.items():
                used = declared & family
                assert used <= {canonical}, (
                    f"{name} declares non-canonical {sorted(used - {canonical})} "
                    f"for the {canonical} concept"
                )

    def test_index_symbols_repo_keeps_repo(self):
        declared = set(self._tools()["index_symbols_repo"].parameters.get("properties", {}))
        assert "repo" in declared
        assert "path" not in declared

    def test_get_symbols_keeps_path_required(self):
        tool = self._tools()["get_symbols"]
        assert {"symbol_ids", "path"} <= set(tool.parameters.get("required", []))

    def test_search_tools_require_query_and_path(self):
        tools = self._tools()
        for name in ("search_semantic", "search_symbols", "search_text", "search_references"):
            required = set(tools[name].parameters.get("required", []))
            assert {"query", "path"} <= required, f"{name} requires {sorted(required)}"


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [1, 4])
async def test_semantic_search_proceeds_with_literal_capacity_busy(tmp_path, monkeypatch, width):
    from unittest.mock import AsyncMock, MagicMock

    from lgrep.server import ProjectState, tools_semantic
    from lgrep.server.runtime import RuntimeSupervisor
    from lgrep.storage import SearchResult, SearchResults

    source = tmp_path / "sample.py"
    source.write_text("needle literal\n")
    supervisor = RuntimeSupervisor(max_workers=width)
    app = LgrepContext()
    app.runtime.shutdown()
    app.runtime = supervisor
    app.embedder = SimpleNamespace(embed_query_async=AsyncMock(return_value=[0.1] * 1024))
    db = MagicMock()
    db.get_latest_indexed_at.return_value = 0
    db.get_indexed_files.return_value = set()
    db.get_zero_chunk_files.return_value = set()
    db.line_repair_done.return_value = True
    db.search_hybrid.return_value = SearchResults(
        results=[SearchResult("sample.py", 1, 1, "needle semantic", 0.91, "hybrid")],
        query_time_ms=1.0,
    )
    indexer = SimpleNamespace(
        project_path=tmp_path, discovery=SimpleNamespace(find_files=lambda: iter([source]))
    )
    state = ProjectState(db=db, indexer=indexer)
    monkeypatch.setattr(
        tools_semantic, "_search_project_path", AsyncMock(return_value=str(tmp_path))
    )
    monkeypatch.setattr(
        tools_semantic, "_ensure_search_project_state", AsyncMock(return_value=state)
    )
    monkeypatch.setattr(tools_semantic, "_schedule_background_reindex", AsyncMock())
    ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))
    monkeypatch.setattr(mcp, "get_context", lambda: ctx)

    loop = asyncio.get_running_loop()
    all_started = asyncio.Event()
    release = threading.Event()
    lock = threading.Lock()
    started = 0
    real_scan = tools_symbols._search_text

    def stalled_scan(*args, **kwargs):
        nonlocal started
        with lock:
            started += 1
            if started == width:
                loop.call_soon_threadsafe(all_started.set)
        release.wait()
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(tools_symbols, "_search_text", stalled_scan)
    literal_calls = [
        asyncio.create_task(mcp.call_tool("search_text", {"query": "needle", "path": str(source)}))
        for _ in range(width)
    ]
    semantic = None
    literal_results = []
    try:
        await asyncio.wait_for(all_started.wait(), 5)
        active = supervisor.snapshot_active_jobs()
        assert len(active) == width
        assert all(job["lane"] == "literal" and job["status"] == "running" for job in active)
        semantic = asyncio.create_task(
            mcp.call_tool("search_semantic", {"query": "needle", "path": str(tmp_path)})
        )
        result = _structured_result(await asyncio.wait_for(semantic, 5))
        assert result["is_stale"] is True
        assert result["results"][0]["file_path"] == "sample.py"
        assert result["results"][0]["snippet"] == "needle semantic"
    finally:
        release.set()
        literal_results = await asyncio.gather(*literal_calls, return_exceptions=True)
        if semantic is not None:
            await asyncio.gather(semantic, return_exceptions=True)
        supervisor.shutdown()
    for literal_result in literal_results:
        data = _structured_result(literal_result)
        assert data["results"]
        assert "needle literal" in data["results"][0]["line"]


class TestSearchSemanticCompactDefault:
    """search_semantic returns compact hits by default; content on request.

    Covers check:pytest/search-semantic-compact-default.
    """

    STORED_CONTENT = (
        "class Greeter:\n\n\t...\n\n"
        "def greet(self, name):\n"
        '    return "Hello, ' + "x" * 130 + '!"\n'
        "\n"
        '    return "done"\n'
    )

    @staticmethod
    def _search_ctx(content=None, line_repair_done=True):
        from unittest.mock import AsyncMock, MagicMock

        from mcp.server.fastmcp import Context

        from lgrep.server import LgrepContext, ProjectState
        from lgrep.storage import SearchResult, SearchResults

        mock_ctx = MagicMock(spec=Context)
        app_ctx = LgrepContext()
        app_ctx.embedder = MagicMock()
        app_ctx.embedder.embed_query_async = AsyncMock(return_value=[0.1] * 1024)
        mock_db = MagicMock()
        mock_db.line_repair_done.return_value = line_repair_done
        state = ProjectState(db=mock_db, indexer=MagicMock())
        app_ctx.projects["/path"] = state
        mock_ctx.request_context.lifespan_context = app_ctx

        results = SearchResults(
            results=[
                SearchResult(
                    "src/greet.py",
                    7,
                    12,
                    content or TestSearchSemanticCompactDefault.STORED_CONTENT,
                    0.91,
                    "hybrid",
                ),
            ],
            query_time_ms=1.0,
        )
        mock_db.search_hybrid.return_value = results
        return mock_ctx

    @pytest.mark.asyncio
    async def test_default_hits_are_compact(self):
        from lgrep.server import search_semantic

        response = await search_semantic(query="greet", path="/path", ctx=self._search_ctx())
        hit = response["results"][0]

        assert set(hit.keys()) == {
            "file_path",
            "start_line",
            "end_line",
            "score",
            "match_type",
            "snippet",
        }
        assert (hit["start_line"], hit["end_line"]) == (7, 12)
        assert "line_number" not in hit
        assert "content" not in hit

    @pytest.mark.asyncio
    async def test_snippet_is_first_three_nonblank_body_lines_capped(self):
        from lgrep.server import search_semantic

        response = await search_semantic(query="greet", path="/path", ctx=self._search_ctx())
        snippet = response["results"][0]["snippet"]
        lines = snippet.split("\n")

        assert len(lines) == 3
        # chonkie's injected header context is stripped: snippet starts at the body.
        assert lines[0] == "def greet(self, name):"
        assert len(lines[1]) == 120  # the 146-char line is capped
        assert lines[2] == '    return "done"'

    @pytest.mark.asyncio
    async def test_snippet_keeps_verbatim_adjacent_definitions(self):
        """A verbatim chunk shaped like the plain injected-header form keeps
        its first definition: stored text alone cannot prove it injected."""
        from lgrep.server import search_semantic

        content = "struct Point {}\n\nfn origin() -> Point {\n    Point {}\n}"
        response = await search_semantic(
            query="point", path="/path", ctx=self._search_ctx(content=content)
        )

        assert response["results"][0]["snippet"].split("\n") == [
            "struct Point {}",
            "fn origin() -> Point {",
            "    Point {}",
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("repair_done", "scheduled"), [(False, True), (True, False)])
    async def test_search_schedules_pending_line_repair(self, repair_done, scheduled):
        """A cached project whose stored line ranges are not yet repaired gets
        a background incremental pass (which runs the repair) from search."""
        from unittest.mock import AsyncMock, patch

        from lgrep.server import search_semantic

        ctx = self._search_ctx(line_repair_done=repair_done)
        with patch(
            "lgrep.server.tools_semantic._schedule_background_reindex", new=AsyncMock()
        ) as schedule:
            response = await search_semantic(query="greet", path="/path", ctx=ctx)

        assert "results" in response
        assert schedule.await_count == (1 if scheduled else 0)

    @pytest.mark.asyncio
    async def test_include_content_adds_stored_text(self):
        from lgrep.server import search_semantic

        response = await search_semantic(
            query="greet", path="/path", include_content=True, ctx=self._search_ctx()
        )
        hit = response["results"][0]

        assert hit["content"] == self.STORED_CONTENT
        # The snippet derives from the content body (per-line caps may truncate).
        assert hit["snippet"].split("\n")[0] in hit["content"]

    def test_include_content_declared_canonical(self):
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        declared = set(tools["search_semantic"].parameters.get("properties", {}))
        assert "include_content" in declared
        assert "content" not in declared
        assert "full_content" not in declared
