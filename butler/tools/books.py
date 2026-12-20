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
import base64
import hashlib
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

# Try this many releases before giving up (dead indexer links are common).
MAX_ADD_ATTEMPTS = 3
TORRENT_FETCH_TIMEOUT = 30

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


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _title_score(result: dict, title: str) -> int:
    """2 if the release name starts with the book title, 1 if it contains it, else 0.

    Stops "Skyward" from matching "Defiant, Skyward (04)" ahead of "Skyward by ...".
    """
    if not title:
        return 0
    t, r = _norm(title), _norm(result.get("title") or "")
    if not t:
        return 0
    if r.startswith(t):
        return 2
    return 1 if t in r else 0


def _magnet_infohash(magnet: str) -> str | None:
    """Lowercase hex v1 infohash from a magnet URI (hex or base32 form)."""
    m = re.search(r"xt=urn:btih:([A-Za-z0-9]+)", magnet)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 40:
        return h.lower()
    if len(h) == 32:
        try:
            return base64.b32decode(h.upper()).hex()
        except ValueError:
            return None
    return None


def _bencode_end(data: bytes, i: int) -> int:
    """Index just past the bencoded value starting at ``data[i]``."""
    c = data[i:i + 1]
    if c == b"i":
        return data.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while data[i:i + 1] != b"e":
            i = _bencode_end(data, i)
        return i + 1
    colon = data.index(b":", i)
    return colon + 1 + int(data[i:colon])


def _torrent_infohash(data: bytes) -> str | None:
    """SHA-1 of the bencoded ``info`` dict of a .torrent file, or None."""
    try:
        if data[:1] != b"d":
            return None
        i = 1
        while data[i:i + 1] != b"e":
            key_end = _bencode_end(data, i)
            colon = data.index(b":", i)
            key = data[colon + 1:key_end]
            value_end = _bencode_end(data, key_end)
            if key == b"info":
                return hashlib.sha1(data[key_end:value_end]).hexdigest()
            i = value_end
    except (ValueError, IndexError):
        return None
    return None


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
                "title": {
                    "type": "string",
                    "description": (
                        "For download: just the book's title (e.g. 'Starsight'). "
                        "Used to pick the release for that exact book, not another "
                        "volume of the series that mentions it."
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
                return await self._download(query, fmt=fmt, title=(kwargs.get("title") or "").strip())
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

    async def _download(self, query: str, fmt: str = "ebook", title: str = "") -> str:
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

        # 2. Rank: the right book first (when we know its title), then the
        #    requested format, then seeders.
        results = [r for r in results if r.get("downloadUrl") or r.get("magnetUrl")]
        if not results:
            return f"Found results but no downloadable torrents for '{query}'."
        if title:
            matching = [r for r in results if _title_score(r, title) > 0]
            if not matching:
                names = "; ".join(r.get("title", "?")[:60] for r in results[:5])
                return (
                    f"No release found whose name contains the title '{title}'. "
                    f"Top results were: {names}. Ask the user before picking one."
                )
            results = matching

        def rank(r: dict) -> tuple:
            return (_title_score(r, title), _format_score(r, fmt), r.get("seeders", 0) or 0)

        results.sort(key=rank, reverse=True)
        best = results[0]
        if _format_score(best, fmt) < 0:
            size_mb = (best.get("size", 0) or 0) / (1024 ** 2)
            return (
                f"No {fmt} release found for '{query}'. Closest match was "
                f"'{best.get('title', '?')}' ({size_mb:.0f} MB), which looks like "
                f"{'an audiobook or collection' if fmt == 'ebook' else 'an ebook'}. "
                "Ask the user whether that is acceptable before downloading it."
            )
        candidates = [r for r in results if _format_score(r, fmt) >= 0][:MAX_ADD_ATTEMPTS]

        category = "audiobooks" if fmt == "audiobook" else "ebooks"
        # qBittorrent sees the HomeServer drive as /data (one mount, so Radarr/
        # Sonarr imports can hardlink); books go straight into the library.
        savepath = "/data/Books/Audiobooks" if category == "audiobooks" else "/data/Books/eBooks"

        # 3. Add the best candidate; if its link is dead or qBittorrent refuses
        #    it, fall through to the next one.
        existing = await self._qbit_existing()
        failures: list[str] = []
        for cand in candidates:
            name = cand.get("title", "Unknown")
            payload = await self._resolve_torrent(cand)
            if isinstance(payload, str):
                failures.append(f"{name[:60]} ({cand.get('indexer', '?')}): {payload}")
                continue
            kind, data = payload
            infohash = _magnet_infohash(data) if kind == "magnet" else _torrent_infohash(data)
            if infohash and infohash in existing:
                have = existing[infohash]
                return (
                    f"Already in qBittorrent: '{have.get('name', name)}' "
                    f"({round((have.get('progress') or 0) * 100)}% done, "
                    f"category {have.get('category') or 'none'}). Nothing new was added."
                )
            err = await self._qbit_add(kind, data, category=category, savepath=savepath)
            if err:
                failures.append(f"{name[:60]} ({cand.get('indexer', '?')}): {err}")
                continue

            size_mb = (cand.get("size", 0) or 0) / (1024 ** 2)
            note = ""
            if failures:
                note = f"\n(Skipped {len(failures)} release(s) that failed: {'; '.join(failures)})"
            return (
                f"Downloading {fmt}: {name}\n"
                f"Size: {size_mb:.1f} MB | Seeders: {cand.get('seeders', 0)} | "
                f"Source: {cand.get('indexer', 'Unknown')}\n"
                f"Sent to qBittorrent (category: {category}). "
                f"It will appear in Audiobookshelf once complete." + note
            )

        return "Error: couldn't add any of the top releases. " + "; ".join(failures)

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

    async def _qbit_existing(self, *, retry: bool = True) -> dict[str, dict]:
        """Torrents already in qBittorrent, keyed by lowercase v1 infohash."""
        if not self._qbit_sid and await self._qbit_login():
            return {}
        session = await self._get_session()
        try:
            async with session.get(
                f"{self.qbit_url}/api/v2/torrents/info", cookies=self._qbit_sid,
            ) as resp:
                if resp.status == 403 and retry and not await self._qbit_login():
                    return await self._qbit_existing(retry=False)
                if resp.status != 200:
                    return {}
                torrents = await resp.json(content_type=None)
        except Exception:
            return {}
        return {t["hash"].lower(): t for t in torrents or [] if t.get("hash")}

    async def _resolve_torrent(self, result: dict) -> tuple[str, Any] | str:
        """Turn a Prowlarr result into ``("magnet", uri)`` or ``("file", bytes)``.

        Prefers the magnet link: qBittorrent adds it synchronously. Otherwise
        fetch the .torrent here instead of handing qBittorrent the Prowlarr URL:
        from 5.3 qBittorrent fetches URLs in the background (HTTP 202), so a dead
        indexer link would fail silently. Returns an error string on failure.
        """
        magnet = result.get("magnetUrl") or ""
        if magnet.startswith("magnet:"):
            return ("magnet", magnet)
        url = result.get("downloadUrl") or magnet
        if not url:
            return "no download link"
        session = await self._get_session()
        try:
            for _ in range(5):  # follow redirects by hand: one may lead to a magnet
                async with session.get(
                    url,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=TORRENT_FETCH_TIMEOUT),
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        url = resp.headers.get("Location", "")
                        if url.startswith("magnet:"):
                            return ("magnet", url)
                        continue
                    body = await resp.read()
                    if resp.status == 200 and body.startswith(b"d"):
                        return ("file", body)
                    return f"indexer link failed (HTTP {resp.status})"
            return "too many redirects"
        except (aiohttp.ClientError, TimeoutError) as e:
            return f"indexer link failed ({e.__class__.__name__})"

    async def _qbit_add(
        self,
        kind: str,
        data: Any,
        category: str = "",
        savepath: str = "",
        *,
        retry: bool = True,
    ) -> str | None:
        """Add a magnet URI or .torrent bytes. Returns an error message, or None on success."""
        if not self._qbit_sid:
            err = await self._qbit_login()
            if err:
                return err

        form = aiohttp.FormData()
        if kind == "magnet":
            form.add_field("urls", data)
        else:
            form.add_field(
                "torrents", data, filename="book.torrent", content_type="application/x-bittorrent",
            )
        if category:
            form.add_field("category", category)
        if savepath:
            form.add_field("savepath", savepath)

        session = await self._get_session()
        async with session.post(
            f"{self.qbit_url}/api/v2/torrents/add", data=form, cookies=self._qbit_sid,
        ) as resp:
            if resp.status == 403 and retry:
                err = await self._qbit_login()
                return err or await self._qbit_add(kind, data, category, savepath, retry=False)
            body = await _qbit_body(resp)
            if resp.status == 409:
                return "qBittorrent already has this torrent"
            if not add_succeeded(resp.status, body):
                return f"qBittorrent refused it (HTTP {resp.status}: {str(body)[:80]})"
        return None
