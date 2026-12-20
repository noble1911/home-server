"""Tests for /chat/stream: keepalives and replies that survive a disconnect.

Run with: pytest butler/api/test_chat_stream.py -v
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.modules.setdefault("pywebpush", MagicMock())

from .models import ChatRequest  # noqa: E402
from .routes import chat  # noqa: E402


@pytest.fixture
def pool():
    p = MagicMock()
    p.pool = AsyncMock()
    return p


def _assistant_saves(pool) -> list[str]:
    return [
        c.args[2] for c in pool.pool.execute.await_args_list
        if "'assistant'" in c.args[0]
    ]


async def _start(pool, events, monkeypatch):
    """Call the route with the LLM stubbed out; return the SSE body iterator."""
    monkeypatch.setattr(chat, "load_user_context", AsyncMock(
        return_value=SimpleNamespace(system_prompt=[], history=[]),
    ))
    monkeypatch.setattr(chat, "get_user_tools", AsyncMock(return_value={}))
    monkeypatch.setattr(chat, "get_embedding_service", MagicMock())
    monkeypatch.setattr(chat, "extract_and_store_facts", AsyncMock())
    monkeypatch.setattr(chat, "stream_chat_with_events", lambda **kw: events())
    resp = await chat.stream_text_chat(
        ChatRequest(message="get the Skyward series"), user_id="ron", pool=pool, tools={},
    )
    return resp.body_iterator


async def _drain_background():
    while chat._background_tasks:
        await asyncio.gather(*list(chat._background_tasks))


@pytest.mark.asyncio
async def test_streams_events_and_saves_reply(pool, monkeypatch):
    async def events():
        yield {"type": "tool_start", "tool": "books"}
        yield {"type": "tool_end", "tool": "books"}
        yield {"type": "text_delta", "delta": "Queued "}
        yield {"type": "text_delta", "delta": "Skyward."}

    body = [chunk async for chunk in await _start(pool, events, monkeypatch)]
    await _drain_background()

    assert body[0] == 'data: {"type": "tool_start", "tool": "books"}\n\n'
    assert body[2] == 'data: {"type": "text_delta", "delta": "Queued "}\n\n'
    done = json.loads(body[-2].removeprefix("data: "))
    assert done["type"] == "done" and done["message_id"]
    assert body[-1] == "data: [DONE]\n\n"
    assert _assistant_saves(pool) == ["Queued Skyward."]
    chat.extract_and_store_facts.assert_awaited_once()


@pytest.mark.asyncio
async def test_keepalive_while_tool_is_slow(pool, monkeypatch):
    monkeypatch.setattr(chat, "KEEPALIVE_SECONDS", 0.01)

    async def events():
        yield {"type": "tool_start", "tool": "books"}
        await asyncio.sleep(0.08)
        yield {"type": "text_delta", "delta": "Done."}

    body = [chunk async for chunk in await _start(pool, events, monkeypatch)]
    await _drain_background()

    assert ": keepalive\n\n" in body
    assert body.index(": keepalive\n\n") > 0
    assert 'data: {"type": "text_delta", "delta": "Done."}\n\n' in body
    assert _assistant_saves(pool) == ["Done."]


@pytest.mark.asyncio
async def test_reply_saved_after_client_disconnects(pool, monkeypatch):
    release = asyncio.Event()

    async def events():
        yield {"type": "tool_start", "tool": "books"}
        await release.wait()  # slow tool still running when the client leaves
        yield {"type": "tool_end", "tool": "books"}
        yield {"type": "text_delta", "delta": "Downloading Skyward."}

    body = await _start(pool, events, monkeypatch)
    first = await body.__anext__()
    assert "tool_start" in first
    await body.aclose()  # what Starlette does when the client disconnects

    release.set()
    await _drain_background()
    assert _assistant_saves(pool) == ["Downloading Skyward."]


@pytest.mark.asyncio
async def test_generation_error_is_reported_and_saved(pool, monkeypatch):
    async def events():
        yield {"type": "text_delta", "delta": "Looking"}
        raise RuntimeError("anthropic down")

    body = [chunk async for chunk in await _start(pool, events, monkeypatch)]
    await _drain_background()

    assert any("Sorry, something went wrong" in c for c in body)
    assert body[-1] == "data: [DONE]\n\n"
    saved = _assistant_saves(pool)
    assert len(saved) == 1 and saved[0].startswith("Looking\n\nSorry")
