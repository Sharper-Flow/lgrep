"""Cancellation must not terminate a private MCP server session."""

import asyncio

import anyio
import pytest
from mcp import types
from mcp.server.fastmcp import FastMCP
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session

import lgrep.server.tools_symbols as symbols


def _reference_server(monkeypatch, run_symbol):
    """Register the production search_references tool over a stubbed symbol lookup."""
    monkeypatch.setattr(symbols, "_run_symbol", run_symbol)
    server = FastMCP("cancellation-test")
    server.tool()(symbols.search_references)
    return server


@pytest.mark.asyncio
async def test_cancelled_reference_search_keeps_session_alive(monkeypatch):
    started = asyncio.Event()
    other_started = asyncio.Event()
    release_other = asyncio.Event()
    request_id = None

    async def run_symbol(ctx, caller, project, local, query, path, **kwargs):
        nonlocal request_id
        if query == "cancel":
            request_id = ctx.request_context.request_id
            started.set()
            await asyncio.Event().wait()
        other_started.set()
        await release_other.wait()
        return {"error": "test result"}

    server = _reference_server(monkeypatch, run_symbol)
    async with asyncio.timeout(10), create_connected_server_and_client_session(server) as client:
        tasks = []
        try:
            cancelled = asyncio.create_task(
                client.call_tool("search_references", {"query": "cancel", "path": "/test"})
            )
            tasks.append(cancelled)
            await started.wait()
            assert request_id is not None
            other = asyncio.create_task(
                client.call_tool("search_references", {"query": "other", "path": "/test"})
            )
            tasks.append(other)
            await other_started.wait()
            await client.send_notification(
                types.ClientNotification(
                    types.CancelledNotification(
                        params=types.CancelledNotificationParams(
                            requestId=request_id, reason="test"
                        )
                    )
                )
            )
            with pytest.raises(McpError, match="Request cancelled"):
                await cancelled
            release_other.set()
            result = await other
            assert result.structuredContent["result"]["error"] == "test result"
            await client.send_ping()
        finally:
            for task in tasks:
                task.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_after_result_leaves_exactly_one_response(monkeypatch):
    """A cancellation after the response begins must not replace or duplicate it."""
    logging_started = asyncio.Event()
    release_logging = asyncio.Event()
    result_ready = asyncio.Event()
    request_id = None
    unexpected_messages = []

    async def run_symbol(ctx, caller, project, local, query, path, **kwargs):
        nonlocal request_id
        request_id = ctx.request_context.request_id
        await ctx.info("first")
        await ctx.info("second")
        result_ready.set()
        return {"error": "test result"}

    async def logging_callback(params):
        logging_started.set()
        await release_logging.wait()

    async def message_handler(message):
        if isinstance(message, Exception):
            unexpected_messages.append(message)

    server = _reference_server(monkeypatch, run_symbol)
    async with (
        asyncio.timeout(10),
        create_connected_server_and_client_session(
            server, logging_callback=logging_callback, message_handler=message_handler
        ) as client,
    ):
        call = asyncio.create_task(
            client.call_tool("search_references", {"query": "result-first", "path": "/test"})
        )
        try:
            await logging_started.wait()
            await result_ready.wait()
            await anyio.wait_all_tasks_blocked()
            assert request_id is not None
            await client.send_notification(
                types.ClientNotification(
                    types.CancelledNotification(
                        params=types.CancelledNotificationParams(
                            requestId=request_id, reason="test"
                        )
                    )
                )
            )
            await anyio.wait_all_tasks_blocked()
            release_logging.set()
            result = await call
            assert result.structuredContent["result"]["error"] == "test result"
            await client.send_ping()
            assert not unexpected_messages
        finally:
            release_logging.set()
            call.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(call, return_exceptions=True)
