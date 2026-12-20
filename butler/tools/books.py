"""Book search and download tool for Butler.

Searches for books via Open Library (falling back to Google Books, then the
iTunes Search API, when it is unreachable), finds torrents via Prowlarr,
and sends them to qBittorrent for download — bypassing the unreliable
Readarr/Bookshelf metadata chain entirely.

Usage:
    tool = BookTool(
        prowlarr_url="http://prowlarr:9696",
        prowlarr_api_key="abc123",
        qbit_url="http://qbittorrent:8081",
        qbit_user="admin",
        qbit_pass="password",
    )
    result = await tool.execute(action="search", query="Dune Frank Herbert")

    # When shutting down
    await tool.close()
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import aiohttp

from .base import Tool
from .qbit_auth import add_succeeded, login_succeeded, session_cookie

logger = logging.getLogger(__name__)

# Prowlarr fans out to every indexer and answers in ~40 s; 45 s was borderline.
DEFAULT_TIMEOUT = 90
# Metadata lookups should be quick; fail fast so the fallback gets a turn.
METADATA_TIMEOUT = 15

OPEN_LIBRARY_URL = "https://openlibrary.org/search.json"
GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
# Keyless, unlike Google Books, whose anonymous quota is shared by everyone and
# is often used up (429 for the whole day).
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"

# Words to strip from query on fallback retry (format-specific noise)
_FORMAT_NOISE = re.compile(
    r"\b(audiobook|ebook|e-book|epub|pdf|m4b|mp3|mobi|kindle)\b",
    re.IGNORECASE,
)

# What a release title looks like per format, and a size sanity band. Public
# trackers don't categorise books, so title words + size are the only signal:
# an "ebook" of 90 MB is almost always an audiobook (or a whole collection).
_FORMAT_HINTS = {
    "ebook": ("epub", "mobi", "azw3", "azw", "pdf", "ebook", "e-book", "kindle", "retail"),
    "audiobook": ("m4b", "mp3", "audiobook", "unabridged", "narrated", "audible"),
}
_EBOOK_MAX_BYTES = 150 * 1024 ** 2
_AUDIOBOOK_MIN_BYTES = 60 * 1024 ** 2


def _format_score(result: dict, fmt: str) -> int:
    """Higher = more likely to be the format the user asked for."""
    title = (result.get("title") or "").lower()
    size = result.get("size") or 0
    score = 0
    if any(h in title for h in _FORMAT_HINTS[fmt]):
        score += 2
    other = "audiobook" if fmt == "ebook" else "ebook"
    if any(h in title for h in _FORMAT_HINTS[other]):
        score -= 3
    if fmt == "ebook":
        score += 1 if size and size <= _EBOOK_MAX_BYTES else -3
    else:
        score += 1 if size >= _AUDIOBOOK_MIN_BYTES else -3
    return score


async def _qbit_body(resp: aiohttp.ClientResponse) -> Any:
    """qBittorrent reply as JSON if it is JSON (5.3+), else as text."""
    text = await resp.text()
    try:
        return json.loads(text)
    except ValueError:
        return text


class BookTool(Tool):
    """Search and download books via Open Library + Prowlarr + qBittorrent.

    Actions:
        search: Find books by title/author using Open Library.
        download: Search Prowlarr for a book torrent and send it to qBittorrent.
    """

    def __init__(
        self,
        prowlarr_url: str = "",
        prowlarr_api_key: str = "",
        qbit_url: str = "",
        qbit_user: str = "admin",
        qbit_pass: str = "",
        timeout: int = DEFAULT_TIMEOUT,
    ):
        self.prowlarr_url = prowlarr_url.rstrip("/")
        self.prowlarr_api_key = prowlarr_api_key
        self.qbit_url = qbit_url.rstrip("/")
        self.qbit_user = qbit_user
        self.qbit_pass = qbit_pass
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        self._qbit_sid: dict[str, str] | None = None  # session cookie, {name: value}

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    # ------------------------------------------------------------------
    # Tool interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "books"

    @property
    def description(self) -> str:
        return (
            "Search for books and download them. "
            "Use 'search' to find books by title or author (via Open Library). "
            "Use 'download' to find and download a book torrent."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "download"],
                    "description": (
                        "search: Find books by title/author. "
                        "download: Search for a torrent and start downloading."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "Search query — book title, author, or both. "
                        "For download, be specific (e.g. 'Dune Frank Herbert epub')."
                    ),
                },
                "format": {
                    "type": "string",
                    "enum": ["audiobook", "ebook"],
                    "description": (
                        "Whether to download as audiobook or ebook. "
                        "Defaults to ebook."
                    ),
                },
            },
            "required": ["action", "query"],
        }

    async def execute(self, **kwargs: Any) -> str:
        action = kwargs.get("action", "")
        query = kwargs.get("query", "").strip()

        if not query:
            return "Error: query is required."

        try:
            if action == "search":
                return await self._search(query)
            elif action == "download":
                fmt = kwargs.get("format", "ebook")
                return await self._download(query, fmt=fmt)
            else:
                return f"Error: Unknown action '{action}'"
        except aiohttp.ClientError as e:
            return f"Error: Connection failed — {e}"
        except TimeoutError:
            return "Error: Request timed out."
        except Exception as e:
            return f"Error: {e}"

    async def _get_json(
        self,
        url: str,
        params: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        """GET ``url`` and return ``(status, json_or_None)``."""
        session = await self._get_session()
        kwargs: dict[str, Any] = {"params": params}
        if headers:
            kwargs["headers"] = headers
        if timeout is not None:
            kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout)
        async with session.get(url, **kwargs) as resp:
            if resp.status != 200:
                return resp.status, None
            return resp.status, await resp.json(content_type=None)

    # ------------------------------------------------------------------
    # Search via Open Library (Google Books, then iTunes, as fallbacks)
    # ------------------------------------------------------------------

    async def _search_open_library(self, query: str) -> list[tuple[str, str, Any]] | None:
        """Return ``[(title, authors, year)]``, or None if Open Library is unavailable."""
        params = {
            "q": query,
            "fields": "key,title,author_name,first_publish_year,isbn,edition_count",
            "limit": 5,
        }
        try:
            status, data = await self._get_json(
                OPEN_LIBRARY_URL, params, timeout=METADATA_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as e:
            logger.warning("Open Library unavailable (%s); falling back to Google Books", e)
            return None
        if status != 200 or not isinstance(data, dict):
            logger.warning("Open Library returned HTTP %s; falling back to Google Books", status)
            return None
        return [
            (
                doc.get("title", "Unknown"),
                ", ".join(doc.get("author_name") or ["Unknown"]),
                doc.get("first_publish_year", ""),
            )
            for doc in data.get("docs", [])
        ]

    async def _search_google_books(self, query: str) -> list[tuple[str, str, Any]] | None:
        """Return ``[(title, authors, year)]``, or None if Google Books is unavailable."""
        try:
            status, data = await self._get_json(
                GOOGLE_BOOKS_URL, {"q": query, "maxResults": 5}, timeout=METADATA_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as e:
            logger.warning("Google Books unavailable: %s", e)
            return None
        if status != 200 or not isinstance(data, dict):
            logger.warning("Google Books returned HTTP %s", status)
            return None
        books = []
        for item in data.get("items") or []:
            info = item.get("volumeInfo") or {}
            title = info.get("title", "Unknown")
            if info.get("subtitle"):
                title = f"{title}: {info['subtitle']}"
            books.append((
                title,
                ", ".join(info.get("authors") or ["Unknown"]),
                (info.get("publishedDate") or "")[:4],
            ))
        return books

    async def _search_itunes(self, query: str) -> list[tuple[str, str, Any]] | None:
        """Return ``[(title, authors, year)]`` from Apple Books, or None if unavailable."""
        try:
            status, data = await self._get_json(
                ITUNES_SEARCH_URL,
                {"term": query, "media": "ebook", "limit": 5},
                timeout=METADATA_TIMEOUT,
            )
        except (aiohttp.ClientError, TimeoutError) as e:
            logger.warning("iTunes Search unavailable: %s", e)
            return None
        if status != 200 or not isinstance(data, dict):
            logger.warning("iTunes Search returned HTTP %s", status)
            return None
        return [
            (
                r.get("trackName", "Unknown"),
                r.get("artistName") or "Unknown",
                (r.get("releaseDate") or "")[:4],
            )
            for r in data.get("results") or []
        ]

    async def _search(self, query: str) -> str:
        """Search Open Library for books, falling back to Google Books, then iTunes."""
        books = await self._search_open_library(query)
        if books is None:
            books = await self._search_google_books(query)
        if books is None:
            books = await self._search_itunes(query)
        if books is None:
            return (
                "Error: Book search is unavailable "
                "(Open Library, Google Books and iTunes all failed)."
            )

        if not books:
            return f"No books found for '{query}'."

        lines = [f"Found {len(books)} result(s) for '{query}':\n"]
        for i, (title, authors, year) in enumerate(books, 1):
            year_str = f" ({year})" if year else ""
            lines.append(f"{i}. {title} by {authors}{year_str}")

        lines.append(
            "\nTo download, use action='download' with a specific query "
            "like 'Dune Frank Herbert epub'."
        )
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Download via Prowlarr → qBittorrent
    # ------------------------------------------------------------------

    async def _download(self, query: str, fmt: str = "ebook") -> str:
        """Search Prowlarr for book torrents and send the best one to qBittorrent."""
        if not self.prowlarr_api_key:
            return "Error: PROWLARR_API_KEY not configured."
        if not self.qbit_url:
            return "Error: QBITTORRENT_URL not configured."

        # 1. Search Prowlarr (unfiltered — public trackers don't use Newznab
        #    categories). Try the bare title first, then with a format word,
        #    and pool the results so format scoring sees everything.
        search_url = f"{self.prowlarr_url}/api/v1/search"
        headers = {"X-Api-Key": self.prowlarr_api_key}
        base = re.sub(r"\s{2,}", " ", _FORMAT_NOISE.sub("", query)).strip() or query
        queries = [base]
        hint = "epub" if fmt == "ebook" else "audiobook"
        if hint not in query.lower():
            queries.append(f"{base} {hint}")
        if query.lower() != base.lower():
            queries.insert(0, query)

        # Each Prowlarr search takes ~40 s (it fans out to every indexer), so
        # run the variants concurrently rather than back to back.
        responses = await asyncio.gather(*(
            self._get_json(search_url, {"query": q, "limit": 25}, headers=headers)
            for q in queries
        ))

        results: list[dict] = []
        seen: set[str] = set()
        for status, data in responses:
            if status == 401:
                return "Error: Invalid Prowlarr API key."
            if status != 200:
                return f"Error: Prowlarr returned HTTP {status}"
            for r in data or []:
                key = r.get("guid") or r.get("downloadUrl") or r.get("title")
                if key and key not in seen:
                    seen.add(key)
                    results.append(r)

        if not results:
            return f"No torrents found for '{query}'. Try a different search term."

        # 2. Pick the best result for the requested format, then by seeders.
        results = [r for r in results if r.get("downloadUrl")]
        if not results:
            return f"Found results but no downloadable torrents for '{query}'."

        results.sort(key=lambda r: (_format_score(r, fmt), r.get("seeders", 0) or 0), reverse=True)
        best = results[0]
        if _format_score(best, fmt) < 0:
            size_mb = (best.get("size", 0) or 0) / (1024 ** 2)
            return (
                f"No {fmt} release found for '{query}'. Closest match was "
                f"'{best.get('title', '?')}' ({size_mb:.0f} MB), which looks like "
                f"{'an audiobook or collection' if fmt == 'ebook' else 'an ebook'}. "
                "Ask the user whether that is acceptable before downloading it."
            )

        title = best.get("title", "Unknown")
        size_mb = (best.get("size", 0) or 0) / (1024 ** 2)
        seeders = best.get("seeders", 0)
        indexer = best.get("indexer", "Unknown")
        download_url = best["downloadUrl"]

        # 3. Send to qBittorrent with format-aware path
        if fmt == "audiobook":
            savepath = "/audiobooks"
            category = "audiobooks"
        else:
            savepath = "/ebooks"
            category = "ebooks"

        add_result = await self._qbit_add(
            download_url, category=category, savepath=savepath
        )
        if add_result is not None:
            return add_result  # Error message

        alternatives = ", ".join(
            f"{r.get('title', '?')[:60]} ({(r.get('size', 0) or 0) / (1024 ** 2):.0f} MB, {r.get('seeders', 0)} seeders)"
            for r in results[1:4]
        )
        return (
            f"Downloading {fmt}: {title}\n"
            f"Size: {size_mb:.1f} MB | Seeders: {seeders} | Source: {indexer}\n"
            f"Sent to qBittorrent (category: {category}). "
            f"It will appear in Audiobookshelf once complete."
            + (f"\nOther candidates: {alternatives}" if alternatives else "")
        )

    # ------------------------------------------------------------------
    # qBittorrent helpers
    # ------------------------------------------------------------------

    async def _qbit_login(self) -> str | None:
        """Authenticate with qBittorrent. Returns error message or None on success."""
        session = await self._get_session()
        try:
            async with session.post(
                f"{self.qbit_url}/api/v2/auth/login",
                data={"username": self.qbit_user, "password": self.qbit_pass},
            ) as resp:
                if not login_succeeded(resp.status, await resp.text()):
                    return "Error: Failed to authenticate with qBittorrent."
                sid = session_cookie(resp.cookies)
                if not sid:
                    return "Error: No session cookie from qBittorrent."
                self._qbit_sid = sid
                return None
        except Exception as e:
            return f"Error connecting to qBittorrent: {e}"

    async def _qbit_add(
        self, download_url: str, category: str = "", savepath: str = ""
    ) -> str | None:
        """Add a torrent to qBittorrent. Returns error message or None on success."""
        if not self._qbit_sid:
            err = await self._qbit_login()
            if err:
                return err

        session = await self._get_session()
        data: dict[str, str] = {"urls": download_url}
        if category:
            data["category"] = category
        if savepath:
            data["savepath"] = savepath

        async with session.post(
            f"{self.qbit_url}/api/v2/torrents/add",
            data=data,
            cookies=self._qbit_sid,
        ) as resp:
            if resp.status == 403:
                # Re-login and retry once
                err = await self._qbit_login()
                if err:
                    return err
                async with session.post(
                    f"{self.qbit_url}/api/v2/torrents/add",
                    data=data,
                    cookies=self._qbit_sid,
                ) as retry_resp:
                    if not add_succeeded(retry_resp.status, await _qbit_body(retry_resp)):
                        return f"Error: qBittorrent rejected the torrent (HTTP {retry_resp.status})"
            elif not add_succeeded(resp.status, await _qbit_body(resp)):
                return f"Error: qBittorrent rejected the torrent (HTTP {resp.status})"

        return None
