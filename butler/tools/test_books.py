"""Tests for BookTool (HTTP mocked)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import aiohttp
import pytest

from .books import (
    GOOGLE_BOOKS_URL,
    ITUNES_SEARCH_URL,
    OPEN_LIBRARY_URL,
    BookTool,
    _magnet_infohash,
    _title_score,
    _torrent_infohash,
)

OL_DATA = {"docs": [{"title": "Skyward", "author_name": ["Brandon Sanderson"], "first_publish_year": 2018}]}
IT_DATA = {"results": [{"trackName": "Skyward", "artistName": "Brandon Sanderson", "releaseDate": "2018-11-06T08:00:00Z"}]}
GB_DATA = {"items": [{"volumeInfo": {"title": "Skyward", "authors": ["Brandon Sanderson"], "publishedDate": "2018-11-06"}}]}


@pytest.fixture
def tool():
    t = BookTool(prowlarr_url="http://prowlarr:9696", prowlarr_api_key="k", qbit_url="http://qbit:8081")
    t._get_json = AsyncMock()
    t._qbit_add = AsyncMock(return_value=None)
    t._qbit_existing = AsyncMock(return_value={})
    t._resolve_torrent = AsyncMock(side_effect=lambda r: ("magnet", r.get("magnetUrl")) if r.get("magnetUrl") else ("file", b"d4:infod4:name1:xee"))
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


def _rel(title, *, magnet=None, size=1_200_000, seeders=10, indexer="X", url="http://dl/x"):
    r = {"guid": title + str(magnet) + indexer, "title": title, "size": size, "seeders": seeders,
         "indexer": indexer, "downloadUrl": url}
    if magnet:
        r["magnetUrl"] = magnet
    return r


HASH_A = "c069af5098c58531b1df0838b033b372c071e4c0"


class TestPickAndAdd:
    def test_title_score_prefers_the_book_itself(self):
        assert _title_score({"title": "Skyward by Brandon Sanderson EPUB"}, "Skyward") == 2
        assert _title_score({"title": "Defiant, Skyward (04) by Brandon Sanderson EPUB"}, "Skyward") == 1
        assert _title_score({"title": "Cytonic by Brandon Sanderson"}, "Skyward") == 0

    def test_infohashes(self):
        assert _magnet_infohash(f"magnet:?xt=urn:btih:{HASH_A.upper()}&dn=x") == HASH_A
        assert _magnet_infohash("magnet:?xt=urn:btih:YBU26UEYYWCTDMO7BA4LAM5TOLAHDZGA") == HASH_A
        import hashlib
        assert _torrent_infohash(b"d8:announce3:abc4:infod4:name1:xee") == hashlib.sha1(b"d4:name1:xe").hexdigest()
        assert _torrent_infohash(b"<?xml error") is None

    @pytest.mark.asyncio
    async def test_title_picks_the_right_volume(self, tool):
        tool._get_json.return_value = (200, [
            _rel("Defiant, Skyward (04) by Brandon Sanderson EPUB", seeders=99),
            _rel("Skyward by Brandon Sanderson EPUB", seeders=5),
        ])
        out = await tool.execute(action="download", query="Skyward Brandon Sanderson", title="Skyward")
        assert out.startswith("Downloading ebook: Skyward by Brandon Sanderson EPUB")

    @pytest.mark.asyncio
    async def test_already_in_qbittorrent(self, tool):
        tool._get_json.return_value = (200, [_rel("Skyward EPUB", magnet=f"magnet:?xt=urn:btih:{HASH_A}")])
        tool._qbit_existing.return_value = {HASH_A: {"name": "Skyward EPUB", "progress": 1.0, "category": "ebooks"}}
        out = await tool.execute(action="download", query="Skyward", title="Skyward")
        assert out.startswith("Already in qBittorrent: 'Skyward EPUB' (100% done")
        tool._qbit_add.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dead_link_falls_through_to_next_release(self, tool):
        tool._get_json.return_value = (200, [
            _rel("Starsight EPUB", seeders=44, indexer="Knaben"),
            _rel("Starsight by Brandon Sanderson EPUB", seeders=24, indexer="1337x"),
        ])
        tool._resolve_torrent.side_effect = ["indexer link failed (HTTP 500)", ("file", b"d4:infod4:name1:yee")]
        out = await tool.execute(action="download", query="Starsight", title="Starsight")
        assert out.startswith("Downloading ebook: Starsight")
        assert "1337x" in out and "HTTP 500" in out
        assert tool._qbit_add.await_count == 1

    @pytest.mark.asyncio
    async def test_all_candidates_fail(self, tool):
        tool._get_json.return_value = (200, [_rel("Starsight EPUB", indexer=str(i)) for i in range(5)])
        tool._resolve_torrent.side_effect = None
        tool._resolve_torrent.return_value = "indexer link failed (HTTP 500)"
        out = await tool.execute(action="download", query="Starsight", title="Starsight")
        assert out.startswith("Error: couldn't add any of the top releases.")
        assert tool._resolve_torrent.await_count == 3

    @pytest.mark.asyncio
    async def test_no_release_matches_title(self, tool):
        tool._get_json.return_value = (200, [_rel("Cytonic by Brandon Sanderson EPUB")])
        out = await tool.execute(action="download", query="Starsight", title="Starsight")
        assert out.startswith("No release found whose name contains the title 'Starsight'")
        tool._qbit_add.assert_not_awaited()
