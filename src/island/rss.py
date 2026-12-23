from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable

try:  # feedparser is a normal project dependency; keep a clear error if missing.
    import feedparser
except Exception as exc:  # pragma: no cover - only hit in a broken install
    feedparser = None  # type: ignore[assignment]
    _IMPORT_ERROR: Exception | None = exc
else:
    _IMPORT_ERROR = None

import httpx

from .contract import NewSpeaker
from .models import Job
from .service import IslandService
from .util import new_id, now_iso, parse_iso


RSS_INITIAL_ITEMS = 3
RSS_MAX_NEW_PER_POLL = 5


class RSSError(RuntimeError):
    pass


class _TextExtractor(HTMLParser):
    """Turn a feed's HTML summary/content into safe plain text paragraphs."""

    BLOCK_TAGS = {"p", "br", "div", "li", "ul", "ol", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip_depth += 1
        elif self._skip_depth == 0 and tag in self.BLOCK_TAGS:
            self.parts.append("\n")
        elif self._skip_depth == 0 and tag == "li":
            self.parts.append("• ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip_depth = max(0, self._skip_depth - 1)
        elif self._skip_depth == 0 and tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def html_to_text(value: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(value or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should not break a feed
        return re.sub(r"<[^>]+>", " ", value or "").strip()
    text = "".join(parser.parts)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def fetch_feed_bytes(url: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 25.0) -> bytes:
    headers = {
        "User-Agent": "PrivateIsland/0.2 (personal RSS reader)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
    }
    try:
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": httpx.Timeout(timeout, connect=10.0),
            "follow_redirects": True,
        }
        if transport is not None:
            kwargs["transport"] = transport
        with httpx.Client(**kwargs) as client:
            response = client.get(url)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise RSSError(f"订阅源返回 HTTP {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        raise RSSError(f"无法连接订阅源：{exc}") from exc
    content = response.content
    if len(content) > 8_000_000:
        raise RSSError("订阅源内容过大")
    return content


def _entry_guid(entry: Any) -> str:
    for key in ("id", "guid", "link", "title"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _entry_published(entry: Any) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        dt = datetime(*parsed[:6], tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except Exception:  # noqa: BLE001
        return None


def _entry_title(entry: Any) -> str:
    title = entry.get("title")
    if isinstance(title, str):
        title = re.sub(r"\s+", " ", title).strip()
    if not title:
        link = entry.get("link") or ""
        title = str(link) if isinstance(link, str) and link else "（无标题）"
    return _clip(str(title), 120) or "（无标题）"


def _entry_html(entry: Any) -> str:
    content = entry.get("content")
    if isinstance(content, list) and content:
        values = [str(item.get("value") or "") for item in content if isinstance(item, dict)]
        best = max(values, key=len) if values else ""
        if best.strip():
            return best
    for key in ("summary", "description"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _entry_body(entry: Any, link: str) -> str:
    text = html_to_text(_entry_html(entry))
    if not text:
        text = _entry_title(entry)
    text = _clip(text, 6000)
    if link and link not in text:
        text += f"\n\n原文链接：{link}"
    return text


def ingest_feed(
    service: IslandService,
    feed_id: str,
    *,
    now: str | None = None,
    fetch: Callable[[str], bytes] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Fetch one feed and turn new entries into disguised news-board threads.

    Returns the number of new threads. Does not use the LLM: AI comments are
    generated later when a news thread is opened (or manually summoned).
    """
    if feedparser is None:
        raise RSSError(f"缺少 feedparser 依赖：{_IMPORT_ERROR}")
    now = now or now_iso()
    feed = service.get_feed(feed_id)
    try:
        content = fetch(feed.url) if fetch is not None else fetch_feed_bytes(feed.url, transport=transport)
        parsed = feedparser.parse(content)
        entries = list(parsed.entries or [])
        if getattr(parsed, "bozo", 0) and not entries:
            raise RSSError(f"无法解析这个订阅源：{getattr(parsed, 'bozo_exception', '未知格式')}")
        feed_title = str((parsed.feed or {}).get("title") or "").strip()
        site_url = str((parsed.feed or {}).get("link") or "").strip()
        with service.db.read() as conn:
            existing_guids = {
                row["guid"] for row in conn.execute("SELECT guid FROM feed_items WHERE feed_id = ?", (feed_id,))
            }
        is_first = len(existing_guids) == 0
        candidates: list[tuple[str, Any]] = []
        seen = set(existing_guids)
        for entry in entries:
            guid = _entry_guid(entry)
            if not guid or guid in seen:
                continue
            seen.add(guid)
            candidates.append((guid, entry))
        limit = RSS_INITIAL_ITEMS if is_first else RSS_MAX_NEW_PER_POLL
        selected = candidates[:limit]
        created = 0
        with service.db.write() as conn:
            still = conn.execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
            if still is None:
                raise RSSError("订阅源已经被移除。")
            board = conn.execute("SELECT * FROM boards WHERE id = ?", (feed.board_id,)).fetchone()
            if board is None:
                raise RSSError("新闻版块不存在。")
            for guid, entry in selected:
                duplicate = conn.execute(
                    "SELECT 1 FROM feed_items WHERE feed_id = ? AND guid = ?", (feed_id, guid)
                ).fetchone()
                if duplicate is not None:
                    continue
                link = entry.get("link") if isinstance(entry.get("link"), str) else ""
                link = (link or "").strip()
                title = _entry_title(entry)
                body = _entry_body(entry, link)
                published_at = _entry_published(entry)
                author_id = service._resolve_speaker(conn, NewSpeaker(type="new"), now)
                thread_id = new_id("th")
                post_id = new_id("pst")
                source = {
                    "feed_id": feed.id,
                    "feed_url": feed.url,
                    "feed_title": feed_title or feed.title,
                    "item_link": link,
                    "guid": guid,
                    "published_at": published_at,
                }
                code = service._allocate_thread_code(conn)
                conn.execute(
                    "INSERT INTO threads (id, board_id, title, hook, author_id, origin, stage, "
                    "initial_generated, created_at, opened_at, last_activity_at, warm_decided, source_json, code) "
                    "VALUES (?, ?, ?, '', ?, 'rss', 'published', 0, ?, NULL, ?, 1, ?, ?)",
                    (
                        thread_id,
                        feed.board_id,
                        title,
                        author_id,
                        now,
                        now,
                        json.dumps(source, ensure_ascii=False),
                        code,
                    ),
                )
                conn.execute(
                    "INSERT INTO posts (id, thread_id, no, author_id, body, origin, created_at) "
                    "VALUES (?, ?, 1, ?, ?, 'rss', ?)",
                    (post_id, thread_id, author_id, body, now),
                )
                conn.execute(
                    "INSERT INTO feed_items (id, feed_id, guid, title, link, published_at, thread_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (new_id("fi"), feed_id, guid, title, link, published_at, thread_id, now),
                )
                created += 1
            conn.execute(
                "UPDATE feeds SET title = CASE WHEN ? != '' THEN ? ELSE title END, "
                "site_url = CASE WHEN ? != '' THEN ? ELSE site_url END, "
                "last_checked_at = ?, last_success_at = ?, last_error = NULL WHERE id = ?",
                (feed_title, feed_title, site_url, site_url, now, now, feed_id),
            )
        return created
    except Exception as exc:
        try:
            with service.db.write() as conn:
                conn.execute(
                    "UPDATE feeds SET last_checked_at = ?, last_error = ? WHERE id = ?",
                    (now, str(exc)[:1000], feed_id),
                )
        except Exception:  # noqa: BLE001
            pass
        raise RSSError(str(exc)) from exc


def run_feed_fetch_job(
    service: IslandService,
    job: Job,
    *,
    fetch: Callable[[str], bytes] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    """Job-queue entry point used by the app worker and tests."""
    try:
        ingest_feed(service, job.target_id, fetch=fetch, transport=transport)
    except Exception as exc:  # noqa: BLE001
        service.fail_job(job.id, str(exc)[:3000])
        return False
    with service.db.write() as conn:
        row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job.id,)).fetchone()
        if row is not None and row["status"] == "running":
            service._mark_job_done(conn, job.id, None, None, None)
    return True


def enqueue_due_feeds(service: IslandService, *, poll_minutes: int, now: str | None = None) -> list[str]:
    """Queue rss_fetch for feeds whose poll interval elapsed, one in flight each."""
    now = now or now_iso()
    now_dt = parse_iso(now)
    queued: list[str] = []
    with service.db.write() as conn:
        feeds = conn.execute("SELECT * FROM feeds WHERE enabled = 1 ORDER BY created_at").fetchall()
        for feed in feeds:
            active = conn.execute(
                "SELECT 1 FROM jobs WHERE kind = 'rss_fetch' AND target_kind = 'feed' "
                "AND target_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (feed["id"],),
            ).fetchone()
            if active is not None:
                continue
            if feed["last_checked_at"]:
                try:
                    last = parse_iso(feed["last_checked_at"])
                except ValueError:
                    last = None
                if last is not None and (now_dt - last).total_seconds() < poll_minutes * 60:
                    continue
            job_id = service._add_job(conn, "rss_fetch", "feed", feed["id"])
            queued.append(job_id)
    return queued


def enqueue_feed_now(service: IslandService, feed_id: str) -> str | None:
    """Manual 'fetch now' for a feed; coalesces with any active fetch."""
    with service.db.write() as conn:
        feed = conn.execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
        if feed is None:
            raise RSSError("找不到这个订阅源。")
        active = conn.execute(
            "SELECT id FROM jobs WHERE kind = 'rss_fetch' AND target_kind = 'feed' "
            "AND target_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (feed_id,),
        ).fetchone()
        if active is not None:
            return str(active["id"])
        return service._add_job(conn, "rss_fetch", "feed", feed_id)
