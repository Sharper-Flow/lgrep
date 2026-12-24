"""MCP queries must not own or duplicate a slow symbol refresh."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

import lgrep.server as server
import lgrep.tools.index_folder as folder
from lgrep.parser.extractor import SymbolExtractor
from lgrep.server import LgrepContext, mcp
from lgrep.server.lifecycle import _shutdown
from lgrep.server.runtime import RuntimeSupervisor
from lgrep.storage import index_store
from lgrep.storage.index_store import IndexStore
from lgrep.symbol_worker import InProcessSymbolWorker
from lgrep.tools import search_symbols
from lgrep.tools.get_symbol import get_symbols
from lgrep.tools.index_folder import index_folder


@pytest.fixture
def slow_refresh(tmp_path, monkeypatch):
    from lgrep.storage import index_store

    root = tmp_path / "checkout"
    root.mkdir()
    store = tmp_path / "symbols"
    monkeypatch.setattr(index_store, "DEFAULT_SYMBOLS_DIR", store)
    for number in range(36):
        (root / f"m{number:02d}.ts").write_text(f"function before_{number}() {{ return 1; }}\n")
    index_folder(str(root), max_files=100)
    index_path = IndexStore()._index_path(str(root))
    old = time.time_ns() - 10_000_000_000
    os.utime(index_path, ns=(old, old))
    for number in range(36):
        target = root / f"m{number:02d}.ts"
        target.write_text(f"function after_{number}() {{ return 2; }}\n")
        os.utime(target, ns=(old + 1_000_000_000, old + 1_000_000_000))

    state = SimpleNamespace(
        root=root,
        started=threading.Event(),
        release=threading.Event(),
        done=threading.Event(),
        calls=0,
        finished=0,
        parses=0,
    )
    parse = SymbolExtractor.extract_full
    refresh = folder._index_folder_with_snapshot

    def held_parse(*args, **kwargs):
        state.parses += 1
        state.started.set()
        assert state.release.wait(30), "test did not release its physical refresh"
        return parse(*args, **kwargs)

    def observed_refresh(*args, **kwargs):
        state.calls += 1
        try:
            return refresh(*args, **kwargs)
        finally:
            state.finished += 1
            if state.finished == state.calls:
                state.done.set()

    monkeypatch.setattr(SymbolExtractor, "extract_full", held_parse)
    monkeypatch.setattr(folder, "_index_folder_with_snapshot", observed_refresh)
    monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
    return state


def context(app):
    return SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))


async def search(app, root, query, **kwargs):
    return await mcp._tool_manager.call_tool(
        "search_symbols", {"query": query, "path": str(root), **kwargs}, context=context(app)
    )


async def drain(state):
    state.release.set()
    assert await asyncio.to_thread(state.done.wait, 10), "physical refresh did not finish"


@pytest.mark.asyncio
async def test_two_queries_return_pending_while_one_observable_refresh_finishes(
    slow_refresh, monkeypatch
):
    state = slow_refresh
    app = LgrepContext()
    monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
    try:
        first = await search(app, state.root, "after_0")
        second = await search(app, state.root, "after_35")
        assert await asyncio.to_thread(state.started.wait, 10)
        assert not state.release.is_set()
        assert [r.get("code") for r in (first, second)] == [
            "indexing_in_progress",
            "indexing_in_progress",
        ], (first, second)
        assert all(r["retryable"] and "results" not in r for r in (first, second))
        assert state.calls == 1
        diagnostics = await mcp._tool_manager.call_tool(
            "lgrep_diagnostics", {}, context=context(app)
        )
        jobs = diagnostics["active_jobs"]
        assert len(jobs) == 1
        assert jobs[0]["kind"] == "symbol_index"
        assert jobs[0]["lane"] == "cold"
        assert jobs[0]["project"] == str(state.root)
        old_id = "m35.ts:function:before_35"
        assert old_id in IndexStore().load(str(state.root)).symbols
        (stale,) = get_symbols([old_id], str(state.root))["symbols"]
        assert "error" in stale and "source" not in stale
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
        await drain(state)
        found = await search(app, state.root, "after_35")
        assert [sym["name"] for sym in found["results"]] == ["after_35"]
        assert state.parses == 36
    finally:
        await drain(state)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_client_cancellation_does_not_open_another_writer(slow_refresh, monkeypatch):
    state = slow_refresh
    app = LgrepContext()
    caller = asyncio.create_task(search(app, state.root, "after_0"))
    try:
        assert await asyncio.to_thread(state.started.wait, 2)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
        pending = await search(app, str(state.root) + "/.", "after_35")
        assert pending.get("code") == "indexing_in_progress", pending
        jobs = app.runtime.snapshot_active_jobs()
        assert len(jobs) == 1 and not jobs[0]["abandoned"]
        assert state.calls == 1
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
        await drain(state)
        result = await search(app, state.root, "after_35")
        assert result["results"][0]["name"] == "after_35"
    finally:
        if not caller.done():
            caller.cancel()
        await asyncio.gather(caller, return_exceptions=True)
        await drain(state)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_failed_acquisition_clears_ownership_and_records_failure(slow_refresh, monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError

    state = slow_refresh
    app = LgrepContext()
    load = search_symbols.load_symbol_index
    attempts = 0

    def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("fixture index read failed")
        return load(*args, **kwargs)

    monkeypatch.setattr(search_symbols, "load_symbol_index", fail_once)
    try:
        with pytest.raises(ToolError, match="fixture index read failed"):
            await search(app, state.root, "after_35")
        assert app._symbol_index_tasks == {}
        failed = app.runtime.snapshot_recent_jobs()
        assert failed[-1]["status"] == "failed"
        assert "fixture index read failed" in failed[-1]["error"]
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
        pending = await search(app, state.root, "after_35")
        assert pending["code"] == "indexing_in_progress"
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
        await drain(state)
        found = await search(app, state.root, "after_35")
        assert found["results"][0]["name"] == "after_35"
    finally:
        if state.calls:
            await drain(state)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_queued_acquisition_is_bounded_and_shutdown_cancels_it(slow_refresh, monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError

    state = slow_refresh
    app = LgrepContext(runtime=RuntimeSupervisor(max_workers=1, max_symbol_workers=1))
    occupied = threading.Event()
    release_symbol = threading.Event()

    def hold_symbol():
        occupied.set()
        assert release_symbol.wait(30)

    worker = asyncio.create_task(
        app.runtime.run_blocking("fixture_symbol", "fixture", None, hold_symbol, lane="symbol")
    )
    try:
        assert await asyncio.to_thread(occupied.wait, 2)
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
        pending = await search(app, state.root, "after_35")
        assert pending["code"] == "indexing_in_progress"
        jobs = [j for j in app.runtime.snapshot_active_jobs() if j["kind"] == "symbol_index"]
        assert len(jobs) == 1 and jobs[0]["status"] == "queued"
        assert not state.started.is_set()
        assert (
            await asyncio.wait_for(
                app.runtime.run_blocking(
                    "fixture_build", "fixture", None, lambda: 42, lane="build"
                ),
                2,
            )
            == 42
        )
        await _shutdown(app)
        assert app._symbol_index_tasks == {}
        assert state.calls == 0
        jobs = [j for j in app.runtime.snapshot_recent_jobs() if j["kind"] == "symbol_index"]
        assert len(jobs) == 1 and jobs[0]["status"] == "cancelled"
        with pytest.raises(ToolError, match="shutting down"):
            await search(app, state.root, "after_35")
    finally:
        release_symbol.set()
        state.release.set()
        await worker
        await _shutdown(app)


@pytest.mark.asyncio
async def test_fresh_symbols_are_available_while_semantic_build_lane_is_busy(slow_refresh):
    state = slow_refresh
    state.release.set()
    index_folder(str(state.root))
    app = LgrepContext(runtime=RuntimeSupervisor(max_build_workers=1))
    occupied = threading.Event()
    release_build = threading.Event()

    def hold_build():
        occupied.set()
        assert release_build.wait(30)

    build = asyncio.create_task(
        app.runtime.run_blocking("index_all", "index_semantic", None, hold_build, lane="build")
    )
    try:
        assert await asyncio.to_thread(occupied.wait, 2)
        result = await search(app, state.root, "after_35")
        assert not release_build.is_set()
        assert [sym["name"] for sym in result["results"]] == ["after_35"]
        assert result["index_refreshed"] is False
    finally:
        release_build.set()
        await build
        await _shutdown(app)


@pytest.mark.asyncio
async def test_shutdown_returns_an_error_without_cancelling_waiting_caller(slow_refresh):
    from mcp.server.fastmcp.exceptions import ToolError

    state = slow_refresh
    app = LgrepContext()
    caller = asyncio.create_task(search(app, state.root, "after_35"))
    shutdown = None
    try:
        assert await asyncio.to_thread(state.started.wait, 2)
        shutdown = asyncio.create_task(_shutdown(app))
        with pytest.raises(ToolError, match="shutting down"):
            await asyncio.wait_for(caller, 2)
        assert not caller.cancelled() and caller.cancelling() == 0
    finally:
        await drain(state)
        await asyncio.gather(caller, return_exceptions=True)
        if shutdown is not None:
            await shutdown
        else:
            await _shutdown(app)


@pytest.mark.asyncio
async def test_concurrent_queries_match_their_own_request_after_shared_refresh(slow_refresh):
    state = slow_refresh
    app = LgrepContext()
    callers = [
        asyncio.create_task(search(app, state.root, "after_0", kind="function", limit=1)),
        asyncio.create_task(search(app, state.root, "after_35", kind="class")),
    ]
    try:
        assert await asyncio.to_thread(state.started.wait, 2)
        state.release.set()
        first, second = await asyncio.gather(*callers)
        assert [sym["name"] for sym in first["results"]] == ["after_0"]
        assert second["results"] == []
        assert state.calls == 1
    finally:
        await drain(state)
        await asyncio.gather(*callers, return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
@pytest.mark.parametrize("query_workers", [1, 2])
async def test_slow_symbol_acquisitions_do_not_starve_other_query_tools(
    slow_refresh, monkeypatch, query_workers
):
    state = slow_refresh
    app = LgrepContext(runtime=RuntimeSupervisor(max_workers=query_workers, max_build_workers=1))
    roots = [state.root.parent / f"repository_{n}" for n in range(query_workers)]
    for root in roots:
        root.mkdir()
    entered = {str(root): threading.Event() for root in roots}
    release = threading.Event()

    def hold_acquisition(path, **_):
        entered[path].set()
        assert release.wait(30)
        return None, False

    monkeypatch.setattr(search_symbols, "load_symbol_index", hold_acquisition)
    callers = [asyncio.create_task(search(app, root, "anything")) for root in roots]
    try:
        # Only the cold width enters; the rest queue behind them.
        running = min(len(roots), app.runtime.max_cold_workers)
        await until(lambda: sum(event.is_set() for event in entered.values()) == running)
        text = await mcp._tool_manager.call_tool(
            "search_text", {"query": "after_35", "path": str(state.root)}, context=context(app)
        )
        assert text["error"] == "", text
        assert any("after_35" in hit["line"] for hit in text["results"])
        assert not release.is_set()
        assert (
            await asyncio.wait_for(
                app.runtime.run_blocking("search_vector", "fixture", None, lambda: "query"), 2
            )
            == "query"
        )
        assert (
            await asyncio.wait_for(
                app.runtime.run_blocking(
                    "index_window", "fixture", None, lambda: "build", lane="build"
                ),
                2,
            )
            == "build"
        )
    finally:
        release.set()
        await asyncio.gather(*callers, return_exceptions=True)
        await _shutdown(app)


# ---------------------------------------------------------------------------
# Cold admission: one owner per checkout, and ready lookups keep their capacity.
# ---------------------------------------------------------------------------

TARGET_ID = "m.py:function:target"


def make_checkout(root):
    root.mkdir()
    (root / "m.py").write_text("def target():\n    return 1\n")
    (root / "u.py").write_text("def caller():\n    return target()\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture
def symbol_store(tmp_path, monkeypatch):
    monkeypatch.setattr(index_store, "DEFAULT_SYMBOLS_DIR", tmp_path / "symbols")
    monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
    return tmp_path


@pytest.fixture
def held_parses(monkeypatch):
    """Hold every parse of a file under the added roots until released."""
    state = SimpleNamespace(
        roots=[], started=threading.Event(), release=threading.Event(), parsed=[]
    )
    parse = SymbolExtractor.extract_full

    def held(self, file_path, *args, **kwargs):
        if any(file_path.is_relative_to(root) for root in state.roots):
            state.parsed.append(file_path)
            state.started.set()
            assert state.release.wait(30), "test did not release its held build"
        return parse(self, file_path, *args, **kwargs)

    monkeypatch.setattr(SymbolExtractor, "extract_full", held)
    yield state
    state.release.set()


def lookup(app, tool, root):
    arguments = {"symbol_ids": [TARGET_ID]} if tool == "get_symbols" else {"query": "target"}
    return mcp._tool_manager.call_tool(tool, {**arguments, "path": str(root)}, context=context(app))


def assert_target(tool, result):
    assert "error" not in result, (tool, result)
    if tool == "get_symbols":
        assert result["symbols"][0]["source"].startswith("def target():"), result
    elif tool == "search_references":
        assert [row["file_path"] for row in result["results"]] == ["u.py"], result
    else:
        assert [symbol["name"] for symbol in result["results"]] == ["target"], result


async def until(predicate):
    async with asyncio.timeout(10):
        while not predicate():
            await asyncio.sleep(0.001)


class ReturnedLookups(InProcessSymbolWorker):
    """Record when a reference or source lookup has left its worker thread."""

    def __init__(self):
        super().__init__()
        self.returned = {"search_references": threading.Event(), "get_symbols": threading.Event()}

    def call(self, op, *args, **kwargs):
        try:
            return super().call(op, *args, **kwargs)
        finally:
            if op in self.returned:
                self.returned[op].set()


@pytest.mark.asyncio
async def test_symbol_reference_and_source_readers_share_one_cold_build(symbol_store, held_parses):
    root = make_checkout(symbol_store / "cold")
    held_parses.roots.append(root)
    worker = ReturnedLookups()
    app = LgrepContext(runtime=RuntimeSupervisor(symbol_worker=worker))
    readers = {}
    try:
        readers["search_symbols"] = asyncio.create_task(lookup(app, "search_symbols", root))
        assert await asyncio.to_thread(held_parses.started.wait, 10)
        for tool in ("search_references", "get_symbols"):
            readers[tool] = asyncio.create_task(lookup(app, tool, root))
            assert await asyncio.to_thread(worker.returned[tool].wait, 5), (
                f"{tool} holds a ready thread while the build runs"
            )
        await until(lambda: sum(app._symbol_index_readers.values()) == 3)
        # The reader that started the build leaves; the build and the others stay.
        first = readers.pop("search_symbols")
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert [job["kind"] for job in app.runtime.snapshot_active_jobs()] == ["symbol_index"]
        held_parses.release.set()
        for tool, reader in readers.items():
            assert_target(tool, await reader)
        assert_target("search_symbols", await lookup(app, "search_symbols", root))
        assert sorted(path.name for path in held_parses.parsed) == ["m.py", "u.py"]
    finally:
        held_parses.release.set()
        await asyncio.gather(*readers.values(), return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_ready_lookups_match_while_every_cold_slot_is_held(symbol_store, monkeypatch):
    ready = make_checkout(symbol_store / "ready")
    index_folder(str(ready))
    # More checkouts than any lane is wide.
    cold = [symbol_store / f"cold_{n}" for n in range(10)]
    for root in cold:
        root.mkdir()
    held = {str(root) for root in cold}
    entered = []
    release = threading.Event()
    load = search_symbols.load_symbol_index

    def hold_cold(path, *args, **kwargs):
        if path in held:
            entered.append(path)
            assert release.wait(30)
        return load(path, *args, **kwargs)

    monkeypatch.setattr(search_symbols, "load_symbol_index", hold_cold)
    app = LgrepContext()
    callers = [asyncio.create_task(lookup(app, "search_symbols", root)) for root in cold]

    def cold_work_is_admitted():
        jobs = app.runtime.snapshot_active_jobs()
        running = sum(job["status"] == "running" for job in jobs)
        return len(jobs) == len(cold) and 0 < running == len(entered)

    try:
        await until(cold_work_is_admitted)
        for tool in ("search_symbols", "search_references", "get_symbols"):
            assert_target(tool, await lookup(app, tool, ready))
        assert not release.is_set()
    finally:
        release.set()
        await asyncio.gather(*callers, return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_locked_checkouts_wait_off_slot_while_an_unrelated_cold_build_completes(
    symbol_store, held_parses
):
    # Two locked checkouts cover every cold slot, and every ready thread here.
    locked = [make_checkout(symbol_store / f"locked_{n}") for n in range(2)]
    other = make_checkout(symbol_store / "other")
    held_parses.roots.extend(locked)
    app = LgrepContext(runtime=RuntimeSupervisor(max_symbol_workers=2))
    writers = [asyncio.create_task(asyncio.to_thread(index_folder, str(root))) for root in locked]
    readers = []
    try:
        await until(lambda: len(held_parses.parsed) == len(locked))
        readers = [asyncio.create_task(lookup(app, "search_symbols", root)) for root in locked]
        await until(lambda: len(app._symbol_index_tasks) == len(locked))
        assert_target("search_symbols", await lookup(app, "search_symbols", other))
        assert not held_parses.release.is_set()
        assert not any(reader.done() for reader in readers)
        # The waiting owners hold no cold slot.
        assert all(job["lane"] != "cold" for job in app.runtime.snapshot_active_jobs())
        held_parses.release.set()
        for reader in readers:
            assert_target("search_symbols", await reader)
        for writer in writers:
            assert "error" not in await writer
        # Each writer published what the waiting reader needed: no second parse.
        assert len(held_parses.parsed) == 2 * len(locked)
    finally:
        held_parses.release.set()
        await asyncio.gather(*readers, *writers, return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_behind_index_serves_stale_references_while_symbols_refresh(
    symbol_store, held_parses
):
    root = make_checkout(symbol_store / "behind")
    index_folder(str(root))
    published = IndexStore()._index_path(str(root))
    old = time.time_ns() - 10_000_000_000
    os.utime(published, ns=(old, old))
    (root / "u.py").write_text("def caller():\n    return target() + 1\n")
    (root / "n.py").write_text("def target_added():\n    return 2\n")
    held_parses.roots.append(root)
    app = LgrepContext(runtime=RuntimeSupervisor(max_symbol_workers=1))
    refreshed = asyncio.create_task(lookup(app, "search_symbols", root))
    try:
        assert await asyncio.to_thread(held_parses.started.wait, 10)
        references = await lookup(app, "search_references", root)
        assert_target("search_references", references)
        assert references["results"][0]["is_stale"] is True
        assert references["stale_file_count"] == 1
        assert not held_parses.release.is_set()
        held_parses.release.set()
        result = await refreshed
        assert sorted(symbol["name"] for symbol in result["results"]) == ["target", "target_added"]
        assert result["index_refreshed"] is True
    finally:
        held_parses.release.set()
        await asyncio.gather(refreshed, return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_every_lookup_returns_a_typed_retry_at_the_internal_limit_then_recovers(
    symbol_store, held_parses, monkeypatch
):
    root = make_checkout(symbol_store / "slow")
    held_parses.roots.append(root)
    app = LgrepContext()
    tools = ("search_symbols", "search_references", "get_symbols")
    monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
    try:
        with capture_logs() as logs:
            pending = await asyncio.gather(*(lookup(app, tool, root) for tool in tools))
        for tool, result in zip(tools, pending, strict=True):
            assert result.get("code") == "indexing_in_progress", (tool, result)
            assert result["retryable"] is True
        retries = [entry for entry in logs if entry["event"] == "symbol_index_retry"]
        assert sorted(entry["tool"] for entry in retries) == sorted(tools)
        assert not any("target" in str(entry) for entry in retries)
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
        held_parses.release.set()
        for tool in tools:
            assert_target(tool, await lookup(app, tool, root))
        assert len(held_parses.parsed) == 2
    finally:
        held_parses.release.set()
        await _shutdown(app)


@pytest.mark.asyncio
async def test_shutdown_ends_a_lookup_waiting_for_another_writer(symbol_store, monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError

    root = make_checkout(symbol_store / "locked")
    app = LgrepContext()
    checks = []
    writer_locked = IndexStore.writer_locked

    def observed(self, path):
        checks.append(path)
        return writer_locked(self, path)

    monkeypatch.setattr(IndexStore, "writer_locked", observed)
    with IndexStore().repo_lock(str(root)):
        reader = asyncio.create_task(lookup(app, "search_references", root))
        try:
            # The owner checks once before it starts to wait, then on every poll.
            await until(lambda: len(checks) >= 2)
            assert app.runtime.snapshot_active_jobs() == []
            await asyncio.wait_for(_shutdown(app), 10)
            with pytest.raises(ToolError, match="shutting down"):
                await asyncio.wait_for(reader, 10)
            assert app._symbol_index_tasks == {}
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await _shutdown(app)


class RecordedCalls(InProcessSymbolWorker):
    """Record each operation a worker thread ran, and hold source reads on request."""

    def __init__(self):
        super().__init__()
        self.ops = []
        self.hold = False
        self.reading = threading.Event()
        self.unblock = threading.Event()

    def call(self, op, *args, **kwargs):
        self.ops.append(op)
        if self.hold and op == "get_symbols":
            self.hold = False
            self.reading.set()
            assert self.unblock.wait(30), "test did not release its source read"
        return super().call(op, *args, **kwargs)


@pytest.mark.asyncio
async def test_lookups_queued_at_the_internal_limit_return_a_typed_retry(symbol_store, monkeypatch):
    root = make_checkout(symbol_store / "missing")
    worker = RecordedCalls()
    app = LgrepContext(runtime=RuntimeSupervisor(max_symbol_workers=1, symbol_worker=worker))
    tools = ("search_references", "get_symbols")
    occupied, release = threading.Event(), threading.Event()

    def hold_ready_lane():
        occupied.set()
        assert release.wait(30)

    def on_ready_lane(fn):
        return app.runtime.run_blocking("fixture", "fixture", None, fn, lane="symbol")

    holder = asyncio.create_task(on_ready_lane(hold_ready_lane))
    try:
        assert await asyncio.to_thread(occupied.wait, 10)
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 1.0)
        pending = await asyncio.gather(*(lookup(app, tool, root) for tool in tools))
        for tool, result in zip(tools, pending, strict=True):
            assert result.get("code") == "indexing_in_progress", (tool, result)
            assert result["retryable"] is True
        ended = {job["kind"]: job["status"] for job in app.runtime.snapshot_recent_jobs()}
        assert ended == dict.fromkeys(tools, "cancelled")
        release.set()
        # One ready thread runs in order, so this returns after anything still queued.
        await on_ready_lane(lambda: None)
        assert worker.ops == []
        monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 10.0)
        for tool in tools:
            assert_target(tool, await lookup(app, tool, root))
    finally:
        release.set()
        await holder
        await _shutdown(app)


@pytest.mark.asyncio
async def test_a_running_source_read_keeps_the_full_tool_timeout(symbol_store, monkeypatch):
    root = make_checkout(symbol_store / "present")
    index_folder(str(root))
    worker = RecordedCalls()
    app = LgrepContext(runtime=RuntimeSupervisor(max_symbol_workers=1, symbol_worker=worker))
    monkeypatch.setattr(server, "TOOL_TIMEOUT_S", 3.0)
    worker.hold = True
    running = asyncio.create_task(lookup(app, "get_symbols", root))
    try:
        assert await asyncio.to_thread(worker.reading.wait, 10)
        # Queued behind it with a later limit: its retry shows the first limit passed.
        queued = await lookup(app, "search_references", root)
        assert queued.get("code") == "indexing_in_progress", queued
        assert not running.done()
        worker.unblock.set()
        assert_target("get_symbols", await running)
    finally:
        worker.unblock.set()
        await asyncio.gather(running, return_exceptions=True)
        await _shutdown(app)


@pytest.mark.asyncio
async def test_prune_reaches_the_worker_on_the_symbol_lane(symbol_store, monkeypatch):
    monkeypatch.setenv("LGREP_SYMBOLS_DIR", str(symbol_store / "symbols"))
    worker = RecordedCalls()
    app = LgrepContext(runtime=RuntimeSupervisor(max_build_workers=1, symbol_worker=worker))
    occupied, release = threading.Event(), threading.Event()

    def hold_build_lane():
        occupied.set()
        assert release.wait(30)

    build = asyncio.create_task(
        app.runtime.run_blocking("fixture", "fixture", None, hold_build_lane, lane="build")
    )
    try:
        assert await asyncio.to_thread(occupied.wait, 10)
        result = await mcp._tool_manager.call_tool("prune_symbols", {}, context=context(app))
        assert result["dry_run"] is True, result
        assert worker.ops == ["prune_symbols"]
        (job,) = app.runtime.snapshot_recent_jobs()
        assert (job["kind"], job["lane"]) == ("prune_symbols", "symbol")
    finally:
        release.set()
        await build
        await _shutdown(app)
