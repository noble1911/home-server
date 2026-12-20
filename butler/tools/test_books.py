"""Tests for BookTool (HTTP mocked)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import aiohttp
import pytest

from .books import GOOGLE_BOOKS_URL, ITUNES_SEARCH_URL, OPEN_LIBRARY_URL, BookTool

OL_DATA = {"docs": [{"title": "Skyward", "author_name": ["Brandon Sanderson"], "first_publish_year": 2018}]}
IT_DATA = {"results": [{"trackName": "Skyward", "artistName": "Brandon Sanderson", "releaseDate": "2018-11-06T08:00:00Z"}]}
GB_DATA = {"items": [{"volumeInfo": {"title": "Skyward", "authors": ["Brandon Sanderson"], "publishedDate": "2018-11-06"}}]}


@pytest.fixture
def tool():
    t = BookTool(prowlarr_url="http://prowlarr:9696", prowlarr_api_key="k", qbit_url="http://qbit:8081")
    t._get_json = AsyncMock()
    t._qbit_add = AsyncMock(return_value=None)
    return t


class TestSearch:
    @pytest.mark.asyncio
    async def test_open_library(self, tool):
        tool._get_json.return_value = (200, OL_DATA)
        out = await tool.execute(action="search", query="Skyward")
        assert "1. Skyward by Brandon Sanderson (2018)" in out
        assert tool._get_json.await_args.args[0] == OPEN_LIBRARY_URL

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [
        aiohttp.ClientConnectionError("refused"),
        TimeoutError(),
        (503, None),
    ])
    async def test_falls_back_to_google_books(self, tool, failure):
        tool._get_json.side_effect = [failure, (200, GB_DATA)]
        out = await tool.execute(action="search", query="Skyward")
        assert "1. Skyward by Brandon Sanderson (2018)" in out
        assert tool._get_json.await_args.args[0] == GOOGLE_BOOKS_URL
        assert tool._get_json.await_args.args[1] == {"q": "Skyward", "maxResults": 5}

    @pytest.mark.asyncio
    async def test_falls_back_to_itunes_when_google_is_rate_limited(self, tool):
        tool._get_json.side_effect = [aiohttp.ClientConnectionError("x"), (429, None), (200, IT_DATA)]
        out = await tool.execute(action="search", query="Skyward")
        assert "1. Skyward by Brandon Sanderson (2018)" in out
        assert tool._get_json.await_args.args[0] == ITUNES_SEARCH_URL

    @pytest.mark.asyncio
    async def test_all_down(self, tool):
        tool._get_json.side_effect = [aiohttp.ClientConnectionError("x"), (500, None), TimeoutError()]
        out = await tool.execute(action="search", query="Skyward")
        assert out.startswith("Error: Book search is unavailable")

    @pytest.mark.asyncio
    async def test_empty_open_library_does_not_fall_back(self, tool):
        tool._get_json.return_value = (200, {"docs": []})
        out = await tool.execute(action="search", query="zzzz")
        assert out == "No books found for 'zzzz'."
        assert tool._get_json.await_count == 1


class TestDownload:
    @pytest.mark.asyncio
    async def test_prowlarr_queries_run_concurrently(self, tool):
        in_flight = 0
        peak = 0

        async def fake_get(url, params, **kwargs):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return 200, [{"guid": params["query"], "title": "Skyward Brandon Sanderson epub",
                          "size": 2_000_000, "seeders": 10, "downloadUrl": "http://dl/" + params["query"]}]

        tool._get_json.side_effect = fake_get
        out = await tool.execute(action="download", query="Skyward ebook", format="ebook")
        assert out.startswith("Downloading ebook: Skyward Brandon Sanderson epub")
        assert tool._get_json.await_count == 3
        assert peak == 3
        tool._qbit_add.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_api_key(self, tool):
        tool._get_json.return_value = (401, None)
        out = await tool.execute(action="download", query="Skyward")
        assert out == "Error: Invalid Prowlarr API key."
        tool._qbit_add.assert_not_awaited()

    def test_prowlarr_timeout_covers_real_latency(self):
        assert BookTool().timeout.total >= 90
