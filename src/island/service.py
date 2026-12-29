from __future__ import annotations

import json
import re
import secrets
import sqlite3
import string
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .contract import (
    BoardPromptBundle,
    CastSpeaker,
    MAX_REPLY_ITEMS,
    NewSpeaker,
    OpContinueBundle,
    RepliesBundle,
    ReplyItem,
    ResidentSpeaker,
    ThreadOpenBundle,
    ThreadStubBundle,
    WeeklyReportBundle,
)
from .attachments import image_data_url, store_image
from .db import Database
from .models import (
    Board,
    Attachment,
    Feed,
    HistoryItem,
    Identity,
    Job,
    PostView,
    Report,
    StylePreset,
    ThreadCastMember,
    ThreadJobState,
    ThreadSummary,
    VisitItem,
)
from .util import new_id, new_report_code, new_thread_code, now_iso, parse_iso


OWNER_ID = "idm_owner"
MAX_RESIDENT_PER_BATCH = 1
DEFAULT_SUMMON_COUNT = 3


class ServiceError(RuntimeError):
    pass


class BundleError(ValueError):
    """The bundle is valid JSON but cannot be applied to this island."""


def _board(row: sqlite3.Row) -> Board:
    return Board(
        id=row["id"],
        slug=row["slug"],
        name=row["name"],
        brief=row["brief"],
        kind=row["kind"],
        position=row["position"],
        created_at=row["created_at"],
        thread_count=row["thread_count"] if "thread_count" in row.keys() else 0,
        stub_count=row["stub_count"] if "stub_count" in row.keys() else 0,
        system_prompt=row["system_prompt"] if "system_prompt" in row.keys() else "",
        prompt_source=row["prompt_source"] if "prompt_source" in row.keys() else "",
        prompt_updated_at=row["prompt_updated_at"] if "prompt_updated_at" in row.keys() else None,
        last_auto_stub_at=row["last_auto_stub_at"] if "last_auto_stub_at" in row.keys() else None,
    )


def _thread(row: sqlite3.Row) -> ThreadSummary:
    return ThreadSummary(
        id=row["id"],
        board_id=row["board_id"],
        board_name=row["board_name"],
        title=row["title"],
        hook=row["hook"],
        author_id=row["author_id"],
        author_code=row["author_code"],
        author_kind=row["author_kind"],
        origin=row["origin"],
        stage=row["stage"],
        initial_generated=row["initial_generated"],
        created_at=row["created_at"],
        opened_at=row["opened_at"],
        last_activity_at=row["last_activity_at"],
        post_count=row["post_count"],
        op_body=row["op_body"] if "op_body" in row.keys() and row["op_body"] is not None else "",
        owner_involved=bool(row["owner_involved"]) if "owner_involved" in row.keys() else False,
        style_id=row["style_id"] if "style_id" in row.keys() and row["style_id"] is not None else "",
        style_prompt=row["style_prompt"] if "style_prompt" in row.keys() and row["style_prompt"] is not None else "",
        deleted_at=row["deleted_at"] if "deleted_at" in row.keys() else None,
        code=row["code"] if "code" in row.keys() and row["code"] is not None else "",
        op_persona=row["op_persona"] if "op_persona" in row.keys() and row["op_persona"] is not None else "",
    )


def _job(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        kind=row["kind"],
        target_kind=row["target_kind"],
        target_id=row["target_id"],
        status=row["status"],
        attempts=row["attempts"],
        error=row["error"],
        model=row["model"],
        prompt_version=row["prompt_version"],
        usage_json=row["usage_json"],
        payload_json=row["payload_json"],
        created_at=row["created_at"],
        run_after=row["run_after"] if "run_after" in row.keys() else None,
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


def _at(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _as_datetime(value: str | None) -> datetime:
    return parse_iso(value) if value else datetime.now(timezone.utc)


def _in_seconds(seconds: float, base: str | None = None) -> str:
    return _at(_as_datetime(base) + timedelta(seconds=max(0.0, float(seconds))))


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _decode_list(text: str | None) -> list[str]:
    try:
        data = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(item) for item in data]


def _identity(row: sqlite3.Row) -> Identity:
    keys = row.keys()
    return Identity(
        id=row["id"],
        code=row["code"],
        kind=row["kind"],
        state=row["state"],
        created_at=row["created_at"],
        retired_at=row["retired_at"],
        origin_post_id=row["origin_post_id"],
        bio=row["bio"] if "bio" in keys and row["bio"] is not None else "",
        traits=_decode_list(row["traits_json"]) if "traits_json" in keys else [],
        voice=row["voice"] if "voice" in keys and row["voice"] is not None else "",
        interests=_decode_list(row["interests_json"]) if "interests_json" in keys else [],
        memory_md=row["memory_md"] if "memory_md" in keys and row["memory_md"] is not None else "",
        has_profile=bool(row["has_profile"]) if "has_profile" in keys else False,
        total_posts=int(row["total_posts"]) if "total_posts" in keys else 0,
    )


def _style(row: sqlite3.Row) -> StylePreset:
    return StylePreset(
        id=row["id"],
        name=row["name"],
        instructions=row["instructions"],
        is_default=bool(row["is_default"]),
        builtin=bool(row["builtin"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _attachment(row: sqlite3.Row) -> Attachment:
    return Attachment(
        id=row["id"],
        post_id=row["post_id"],
        filename=row["filename"],
        stored_name=row["stored_name"],
        mime=row["mime"],
        size=int(row["size"]),
        sha256=row["sha256"],
        created_at=row["created_at"],
    )


def _report(row: sqlite3.Row) -> Report:
    return Report(
        id=row["id"],
        title=row["title"],
        body=row["body"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        scope_board_id=row["scope_board_id"],
        scope_name=row["scope_name"],
        stats_json=row["stats_json"],
        created_at=row["created_at"],
        job_id=row["job_id"],
        code=(row["code"] if "code" in row.keys() and row["code"] is not None else ""),
    )


def _cast(row: sqlite3.Row) -> ThreadCastMember:
    return ThreadCastMember(
        thread_id=row["thread_id"],
        identity_id=row["identity_id"],
        code=row["code"],
        kind=row["kind"],
        memory=row["memory"] or "",
        post_count=int(row["post_count"] or 0),
        first_spoke_at=row["first_spoke_at"],
        last_spoke_at=row["last_spoke_at"],
        is_op=bool(row["is_op"]),
        pending=row["pending_target_no"] is not None,
        pending_target_no=row["pending_target_no"],
    )


_THREAD_SELECT = """
SELECT t.*,
       b.name AS board_name,
       i.code AS author_code,
       i.kind AS author_kind,
       (SELECT COUNT(*) FROM posts p WHERE p.thread_id = t.id AND p.deleted_at IS NULL) AS post_count,
       (SELECT p.body FROM posts p WHERE p.thread_id = t.id AND p.no = 1 AND p.deleted_at IS NULL LIMIT 1) AS op_body,
       EXISTS(SELECT 1 FROM posts px WHERE px.thread_id = t.id AND px.deleted_at IS NULL AND px.author_id = 'idm_owner') AS owner_involved
FROM threads t
JOIN boards b ON b.id = t.board_id
LEFT JOIN identities i ON i.id = t.author_id
"""

_BOARD_SELECT = """
SELECT b.*,
       (SELECT COUNT(*) FROM threads t WHERE t.board_id = b.id AND t.deleted_at IS NULL) AS thread_count,
       (SELECT COUNT(*) FROM threads t WHERE t.board_id = b.id AND t.stage = 'stub' AND t.deleted_at IS NULL) AS stub_count
FROM boards b
"""

_IDENTITY_SELECT = """
SELECT i.*,
       rp.bio AS bio,
       rp.traits_json AS traits_json,
       rp.voice AS voice,
       rp.interests_json AS interests_json,
       rp.memory_md AS memory_md,
       CASE WHEN rp.identity_id IS NULL THEN 0 ELSE 1 END AS has_profile,
       (SELECT COUNT(*) FROM posts p WHERE p.author_id = i.id AND p.deleted_at IS NULL) AS total_posts
FROM identities i
LEFT JOIN resident_profiles rp ON rp.identity_id = i.id
"""


class IslandService:
    """All business writes go through here, one short SQLite transaction each."""

    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ boards

    def list_boards(self) -> list[Board]:
        with self.db.read() as conn:
            rows = conn.execute(_BOARD_SELECT + " WHERE b.archived_at IS NULL ORDER BY b.position, b.created_at").fetchall()
        return [_board(row) for row in rows]

    def get_board(self, board_id: str) -> Board:
        with self.db.read() as conn:
            row = conn.execute(_BOARD_SELECT + " WHERE b.id = ?", (board_id,)).fetchone()
        if row is None:
            raise ServiceError("找不到这个版块。")
        return _board(row)

    def create_board(self, name: str, brief: str) -> Board:
        name = name.strip()
        brief = brief.strip()
        if not name:
            raise ServiceError("版块名不能为空。")
        if len(name) > 40:
            raise ServiceError("版块名最多 40 个字。")
        if len(brief) > 800:
            raise ServiceError("兴趣设定最多 800 个字。")
        now = now_iso()
        with self.db.write() as conn:
            exists = conn.execute(
                "SELECT 1 FROM boards WHERE lower(name) = lower(?) AND archived_at IS NULL",
                (name,),
            ).fetchone()
            if exists:
                raise ServiceError("已经有同名版块了。")
            board_id = new_id("brd")
            slug = "board-" + board_id.split("_", 1)[1]
            position = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS pos FROM boards").fetchone()["pos"]
            conn.execute(
                "INSERT INTO boards (id, slug, name, brief, kind, position, created_at) "
                "VALUES (?, ?, ?, ?, 'normal', ?, ?)",
                (board_id, slug, name, brief, position, now),
            )
            row = conn.execute(_BOARD_SELECT + " WHERE b.id = ?", (board_id,)).fetchone()
        assert row is not None
        return _board(row)

    def update_board(
        self, board_id: str, *, name: str, brief: str, system_prompt: str | None = None
    ) -> Board:
        name = name.strip()
        brief = brief.strip()
        if not name:
            raise ServiceError("版块名不能为空。")
        if len(name) > 40:
            raise ServiceError("版块名最多 40 个字。")
        if len(brief) > 800:
            raise ServiceError("兴趣设定最多 800 个字。")
        if system_prompt is not None and len(system_prompt.strip()) > 4000:
            raise ServiceError("系统提示词最多 4000 个字。")
        now = now_iso()
        with self.db.write() as conn:
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个版块。")
            duplicate = conn.execute(
                "SELECT 1 FROM boards WHERE lower(name) = lower(?) AND id != ? AND archived_at IS NULL",
                (name, board_id),
            ).fetchone()
            if duplicate is not None:
                raise ServiceError("已经有同名版块了。")

            prompt_value = row["system_prompt"] or ""
            prompt_source = row["prompt_source"] or ""
            prompt_changed = False
            if system_prompt is not None:
                cleaned = system_prompt.strip()
                if cleaned != prompt_value:
                    prompt_value = cleaned
                    prompt_source = "manual" if cleaned else ""
                    prompt_changed = True
            brief_changed = name != row["name"] or brief != row["brief"]
            if brief_changed and prompt_source == "ai" and not prompt_changed:
                # An AI-written prompt is derived from the name/brief. If those
                # changed, let the AI rewrite it instead of keeping stale text.
                prompt_value = ""
                prompt_source = ""
                prompt_changed = True
            conn.execute(
                "UPDATE boards SET name = ?, brief = ?, system_prompt = ?, prompt_source = ?, "
                "prompt_updated_at = CASE WHEN ? THEN ? ELSE prompt_updated_at END WHERE id = ?",
                (name, brief, prompt_value, prompt_source, 1 if prompt_changed else 0, now, board_id),
            )
            updated = conn.execute(_BOARD_SELECT + " WHERE b.id = ?", (board_id,)).fetchone()
        assert updated is not None
        return _board(updated)

    def request_board_prompt(self, board_id: str, *, force: bool = False) -> str | None:
        """Ask AI to write this board's detailed atmosphere prompt.

        Non-forced calls happen once per board; a failed attempt is not retried
        automatically on every scheduler tick (the owner can use the settings
        screen to retry or edit the prompt).
        """
        with self.db.write() as conn:
            board = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            if board is None:
                raise ServiceError("找不到这个版块。")
            if not force and (board["system_prompt"] or "").strip():
                return None
            active = conn.execute(
                "SELECT id, payload_json FROM jobs WHERE kind = 'board_prompt' AND target_kind = 'board' "
                "AND target_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (board_id,),
            ).fetchone()
            if active is not None:
                try:
                    active_force = bool(json.loads(active["payload_json"] or "{}").get("force"))
                except ValueError:
                    active_force = False
                if not force or active_force:
                    return str(active["id"])
            if not force:
                latest = conn.execute(
                    "SELECT status FROM jobs WHERE kind = 'board_prompt' AND target_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (board_id,),
                ).fetchone()
                # A failed attempt is not retried by every 2-second tick. A
                # completed one whose prompt was cleared (brief changed) should
                # be allowed to regenerate.
                if latest is not None and latest["status"] == "failed":
                    return None
            return self._add_job(
                conn,
                "board_prompt",
                "board",
                board_id,
                {"force": True} if force else None,
            )

    def ensure_auto_stub_fill(
        self,
        board_id: str,
        *,
        target: int,
        cooldown_minutes: int,
        now: str | None = None,
    ) -> str | None:
        """Top up unopened drafts, at most once per cooldown window per board."""
        now = now or now_iso()
        with self.db.write() as conn:
            board = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            if board is None or board["archived_at"] is not None:
                return None
            if board["kind"] == "news":
                return None  # the news board is fed by RSS, not by invented drafts
            last = board["last_auto_stub_at"]
            if last:
                elapsed = (parse_iso(now) - parse_iso(last)).total_seconds()
                if elapsed < cooldown_minutes * 60:
                    return None
            stub_count = conn.execute(
                "SELECT COUNT(*) AS n FROM threads WHERE board_id = ? AND stage = 'stub'",
                (board_id,),
            ).fetchone()["n"]
            missing = int(target) - int(stub_count)
            if missing <= 0:
                return None
            active = conn.execute(
                "SELECT 1 FROM jobs WHERE kind = 'stub_ideas' AND target_kind = 'board' "
                "AND target_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (board_id,),
            ).fetchone()
            if active is not None:
                return None
            job_id = self._add_job(
                conn, "stub_ideas", "board", board_id, {"count": min(missing, 3), "auto": True}
            )
            conn.execute("UPDATE boards SET last_auto_stub_at = ? WHERE id = ?", (now, board_id))
            return job_id

    def warm_some_stubs(
        self,
        *,
        probability: float,
        now: str | None = None,
        rng: Any | None = None,
    ) -> list[str]:
        """Randomly choose unopened drafts and let the AI open + answer them."""
        if probability <= 0:
            return []
        rng = rng or secrets.SystemRandom()
        now = now or now_iso()
        queued: list[str] = []
        with self.db.write() as conn:
            rows = conn.execute(
                "SELECT t.id FROM threads t JOIN boards b ON b.id = t.board_id "
                "WHERE t.stage = 'stub' AND t.warm_decided = 0 AND t.origin = 'ai' "
                "AND b.kind != 'news' AND b.archived_at IS NULL"
            ).fetchall()
            for row in rows:
                chosen = rng.random() < probability
                conn.execute("UPDATE threads SET warm_decided = 1 WHERE id = ?", (row["id"],))
                if not chosen:
                    continue
                active = conn.execute(
                    "SELECT 1 FROM jobs WHERE kind = 'open_stub' AND target_kind = 'thread' "
                    "AND target_id = ? AND status IN ('queued', 'running') LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if active is None:
                    queued.append(self._add_job(conn, "open_stub", "thread", row["id"], {"auto": True}))
        return queued

    # ----------------------------------------------------------------- threads

    def list_threads(self, board_id: str) -> list[ThreadSummary]:
        with self.db.read() as conn:
            rows = conn.execute(
                _THREAD_SELECT
                + " WHERE t.board_id = ? AND t.deleted_at IS NULL ORDER BY t.last_activity_at DESC, t.created_at DESC",
                (board_id,),
            ).fetchall()
        return [_thread(row) for row in rows]

    def get_thread(self, thread_id: str, *, include_deleted: bool = False) -> ThreadSummary:
        with self.db.read() as conn:
            row = conn.execute(
                _THREAD_SELECT
                + (" WHERE t.id = ?" if include_deleted else " WHERE t.id = ? AND t.deleted_at IS NULL"),
                (thread_id,),
            ).fetchone()
        if row is None:
            raise ServiceError("找不到这个串。")
        return _thread(row)

    def create_thread(
        self, board_id: str, title: str, body: str, *, image_path: str | None = None
    ) -> str:
        title = title.strip()
        body = body.strip()
        if not title:
            raise ServiceError("标题不能为空。")
        if len(title) > 120:
            raise ServiceError("标题最多 120 个字。")
        if not body:
            raise ServiceError("正文不能为空。")
        if len(body) > 12000:
            raise ServiceError("正文最多 12000 个字。")
        now = now_iso()
        thread_id = new_id("th")
        with self.db.write() as conn:
            board = conn.execute("SELECT id FROM boards WHERE id = ? AND archived_at IS NULL", (board_id,)).fetchone()
            if board is None:
                raise ServiceError("找不到这个版块。")
            code = self._allocate_thread_code(conn)
            conn.execute(
                "INSERT INTO threads (id, board_id, title, hook, author_id, origin, stage, initial_generated, "
                "created_at, last_activity_at, code) VALUES (?, ?, ?, '', ?, 'owner', 'published', 0, ?, ?, ?)",
                (thread_id, board_id, title, OWNER_ID, now, now, code),
            )
            post_id = new_id("pst")
            conn.execute(
                "INSERT INTO posts (id, thread_id, no, author_id, body, origin, created_at) "
                "VALUES (?, ?, 1, ?, ?, 'owner', ?)",
                (post_id, thread_id, OWNER_ID, body, now),
            )
            if image_path:
                self._attach_image(conn, post_id, image_path, now)
            self._record_body_references(conn, post_id, thread_id, body, strict=False)
        return thread_id

    def list_posts(self, thread_id: str) -> list[PostView]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT p.*, i.code AS author_code, i.kind AS author_kind "
                "FROM posts p JOIN identities i ON i.id = p.author_id "
                "WHERE p.thread_id = ? AND p.deleted_at IS NULL ORDER BY p.no",
                (thread_id,),
            ).fetchall()
            quote_rows = conn.execute(
                "SELECT q.post_id, q.quoted_no FROM quotes q JOIN posts p ON p.id = q.post_id "
                "WHERE p.thread_id = ? AND q.quoted_thread_id = p.thread_id ORDER BY q.quoted_no",
                (thread_id,),
            ).fetchall()
            attachment_rows = conn.execute(
                "SELECT a.* FROM attachments a JOIN posts p ON p.id = a.post_id "
                "WHERE p.thread_id = ? AND p.deleted_at IS NULL ORDER BY a.created_at, a.rowid",
                (thread_id,),
            ).fetchall()
        qmap: dict[str, list[int]] = {}
        for q in quote_rows:
            qmap.setdefault(q["post_id"], []).append(int(q["quoted_no"]))
        amap: dict[str, list[Attachment]] = {}
        for row in attachment_rows:
            amap.setdefault(row["post_id"], []).append(_attachment(row))
        return [
            PostView(
                id=row["id"],
                thread_id=row["thread_id"],
                no=row["no"],
                author_id=row["author_id"],
                author_code=row["author_code"],
                author_kind=row["author_kind"],
                body=row["body"],
                reply_to_no=row["reply_to_no"],
                stance=row["stance"],
                reason=row["reason"],
                created_at=row["created_at"],
                origin=row["origin"],
                quotes=qmap.get(row["id"], []),
                edited_at=row["edited_at"] if "edited_at" in row.keys() else None,
                images=amap.get(row["id"], []),
            )
            for row in rows
        ]

    def add_owner_reply(
        self,
        thread_id: str,
        body: str,
        auto_generate: bool = False,
        delay_seconds: float = 0.0,
        reply_to_no: int | None = None,
        image_path: str | None = None,
    ) -> int:
        body = body.strip()
        if not body:
            raise ServiceError("回复不能为空。")
        if len(body) > 12000:
            raise ServiceError("回复最多 12000 个字。")
        now = now_iso()
        with self.db.write() as conn:
            thread = conn.execute(
                "SELECT stage, deleted_at FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if thread is None:
                raise ServiceError("找不到这个串。")
            if thread["deleted_at"] is not None:
                raise ServiceError("这个串已经被删除。")
            if thread["stage"] != "published":
                raise ServiceError("草稿串还没有成形，不能回复。")
            target_author_id: str | None = None
            if reply_to_no is not None:
                target = conn.execute(
                    "SELECT author_id FROM posts WHERE thread_id = ? AND no = ? AND deleted_at IS NULL",
                    (thread_id, reply_to_no),
                ).fetchone()
                if target is None:
                    raise ServiceError("要回复的楼层不存在或已经被删除。")
                target_author_id = str(target["author_id"])
            next_no = conn.execute(
                "SELECT COALESCE(MAX(no), 0) + 1 AS n FROM posts WHERE thread_id = ?", (thread_id,)
            ).fetchone()["n"]
            post_id = new_id("pst")
            conn.execute(
                "INSERT INTO posts (id, thread_id, no, author_id, body, reply_to_no, origin, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'owner', ?)",
                (post_id, thread_id, next_no, OWNER_ID, body, reply_to_no, now),
            )
            conn.execute("UPDATE threads SET last_activity_at = ? WHERE id = ?", (now, thread_id))
            if image_path:
                self._attach_image(conn, post_id, image_path, now)
            self._record_body_references(conn, post_id, thread_id, body, strict=False)
            if target_author_id is not None and target_author_id != OWNER_ID:
                # Replying to an islander commits them to answer in the next growth batch.
                self._ensure_cast(conn, thread_id, target_author_id, now)
                conn.execute(
                    "INSERT INTO thread_pending_replies (thread_id, identity_id, target_no, created_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(thread_id, identity_id) DO UPDATE SET "
                    "target_no = excluded.target_no, created_at = excluded.created_at",
                    (thread_id, target_author_id, next_no, now),
                )
            if auto_generate:
                self._enqueue_growth(
                    conn,
                    thread_id,
                    "after_my_reply",
                    run_after=_in_seconds(delay_seconds, now),
                    extend_wait=True,
                )
        return int(next_no)

    # ---------------------------------------------------- edit / delete / merge

    def get_post(self, post_id: str) -> PostView:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT thread_id FROM posts WHERE id = ? AND deleted_at IS NULL", (post_id,)
            ).fetchone()
        if row is None:
            raise ServiceError("找不到这条发言。")
        for post in self.list_posts(row["thread_id"]):
            if post.id == post_id:
                return post
        raise ServiceError("找不到这条发言。")

    def edit_post(self, post_id: str, body: str) -> str:
        body = body.strip()
        if not body:
            raise ServiceError("正文不能为空。")
        if len(body) > 12000:
            raise ServiceError("正文最多 12000 个字。")
        now = now_iso()
        with self.db.write() as conn:
            row = conn.execute(
                "SELECT p.thread_id, p.deleted_at, t.deleted_at AS thread_deleted_at "
                "FROM posts p JOIN threads t ON t.id = p.thread_id WHERE p.id = ?",
                (post_id,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None or row["thread_deleted_at"] is not None:
                raise ServiceError("找不到这条发言，它可能已经被删除。")
            conn.execute("UPDATE posts SET body = ?, edited_at = ? WHERE id = ?", (body, now, post_id))
            self._record_body_references(conn, post_id, str(row["thread_id"]), body, strict=False)
            return str(row["thread_id"])

    def delete_post(self, post_id: str) -> str:
        """Soft-delete one reply. Floor numbers are never reused or renumbered."""
        now = now_iso()
        with self.db.write() as conn:
            row = conn.execute(
                "SELECT p.thread_id, p.no, p.deleted_at, t.deleted_at AS thread_deleted_at "
                "FROM posts p JOIN threads t ON t.id = p.thread_id WHERE p.id = ?",
                (post_id,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None or row["thread_deleted_at"] is not None:
                raise ServiceError("找不到这条发言，它可能已经被删除。")
            if int(row["no"]) == 1:
                raise ServiceError("一楼不能单独删除；请删除整个串。")
            conn.execute("UPDATE posts SET deleted_at = ? WHERE id = ?", (now, post_id))
            return str(row["thread_id"])

    def delete_thread(self, thread_id: str) -> None:
        now = now_iso()
        with self.db.write() as conn:
            row = conn.execute("SELECT deleted_at FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if row is None or row["deleted_at"] is not None:
                raise ServiceError("这个串已经不存在或已被删除。")
            conn.execute("UPDATE threads SET deleted_at = ? WHERE id = ?", (now, thread_id))
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? "
                "WHERE target_kind = 'thread' AND target_id = ? AND status = 'queued'",
                (now, thread_id),
            )

    def delete_board(self, board_id: str) -> dict[str, int]:
        """Hide a board and its threads, keeping an auditable copy in SQLite."""
        now = now_iso()
        with self.db.write() as conn:
            board = conn.execute(
                "SELECT * FROM boards WHERE id = ? AND archived_at IS NULL", (board_id,)
            ).fetchone()
            if board is None:
                raise ServiceError("找不到这个版块，它可能已经被删除。")
            thread_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM threads WHERE board_id = ? AND deleted_at IS NULL",
                    (board_id,),
                ).fetchone()["n"]
            )
            feed_count = int(
                conn.execute("SELECT COUNT(*) AS n FROM feeds WHERE board_id = ?", (board_id,)).fetchone()["n"]
            )
            conn.execute("UPDATE boards SET archived_at = ? WHERE id = ?", (now, board_id))
            conn.execute(
                "UPDATE threads SET deleted_at = COALESCE(deleted_at, ?) WHERE board_id = ?",
                (now, board_id),
            )
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? "
                "WHERE status = 'queued' AND target_kind = 'board' AND target_id = ?",
                (now, board_id),
            )
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? "
                "WHERE status = 'queued' AND target_kind = 'thread' "
                "AND target_id IN (SELECT id FROM threads WHERE board_id = ?)",
                (now, board_id),
            )
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? "
                "WHERE status = 'queued' AND target_kind = 'feed' "
                "AND target_id IN (SELECT id FROM feeds WHERE board_id = ?)",
                (now, board_id),
            )
            conn.execute("DELETE FROM feeds WHERE board_id = ?", (board_id,))
            return {"threads": thread_count, "feeds": feed_count}

    def merge_boards(
        self,
        board_a_id: str,
        board_b_id: str,
        *,
        new_name: str,
        new_brief: str,
        keep_thread_ids: set[str] | list[str],
    ) -> Board:
        """Merge two boards into a new one, keeping only the selected threads.

        Threads not selected are soft-deleted; the two source boards are archived.
        The new board starts with an empty system prompt so AI can write one for
        the merged interest (or the owner can edit it afterwards).
        """
        new_name = new_name.strip()
        new_brief = new_brief.strip()
        if not new_name:
            raise ServiceError("新板块名不能为空。")
        if len(new_name) > 40:
            raise ServiceError("新板块名最多 40 个字。")
        if len(new_brief) > 800:
            raise ServiceError("新板块简介最多 800 个字。")
        if board_a_id == board_b_id:
            raise ServiceError("需要选择两个不同的版块。")
        keep = {str(item) for item in keep_thread_ids}
        now = now_iso()
        with self.db.write() as conn:
            rows = conn.execute(
                "SELECT * FROM boards WHERE id IN (?, ?) AND archived_at IS NULL",
                (board_a_id, board_b_id),
            ).fetchall()
            if len(rows) != 2:
                raise ServiceError("要合并的版块不存在或已经被删除。")
            duplicate = conn.execute(
                "SELECT 1 FROM boards WHERE lower(name) = lower(?) AND archived_at IS NULL "
                "AND id NOT IN (?, ?)",
                (new_name, board_a_id, board_b_id),
            ).fetchone()
            if duplicate is not None:
                raise ServiceError("已经有同名版块了，请给合并后的版块换一个名字。")
            all_threads = conn.execute(
                "SELECT id FROM threads WHERE board_id IN (?, ?) AND deleted_at IS NULL",
                (board_a_id, board_b_id),
            ).fetchall()
            all_ids = {str(row["id"]) for row in all_threads}
            keep = keep & all_ids
            remove = all_ids - keep
            feed_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM feeds WHERE board_id IN (?, ?)",
                    (board_a_id, board_b_id),
                ).fetchone()["n"]
            )
            kind = "news" if (feed_count > 0 or any(row["kind"] == "news" for row in rows)) else "normal"
            new_board_id = new_id("brd")
            slug = "merged-" + new_board_id.split("_", 1)[1]
            position = min(int(row["position"]) for row in rows)
            conn.execute(
                "INSERT INTO boards (id, slug, name, brief, kind, position, created_at, system_prompt, prompt_source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '', '')",
                (new_board_id, slug, new_name, new_brief, kind, position, now),
            )
            if keep:
                placeholders = ",".join("?" for _ in keep)
                conn.execute(
                    f"UPDATE threads SET board_id = ? WHERE id IN ({placeholders})",
                    (new_board_id, *sorted(keep)),
                )
            if remove:
                placeholders = ",".join("?" for _ in remove)
                conn.execute(
                    f"UPDATE threads SET deleted_at = ? WHERE id IN ({placeholders})",
                    (now, *sorted(remove)),
                )
                conn.execute(
                    f"UPDATE jobs SET status = 'cancelled', finished_at = ? "
                    f"WHERE status = 'queued' AND target_kind = 'thread' AND target_id IN ({placeholders})",
                    (now, *sorted(remove)),
                )
            if kind == "news":
                conn.execute(
                    "UPDATE feeds SET board_id = ? WHERE board_id IN (?, ?)",
                    (new_board_id, board_a_id, board_b_id),
                )
            else:
                conn.execute("DELETE FROM feeds WHERE board_id IN (?, ?)", (board_a_id, board_b_id))
            conn.execute(
                "UPDATE boards SET archived_at = ? WHERE id IN (?, ?)",
                (now, board_a_id, board_b_id),
            )
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? "
                "WHERE status = 'queued' AND target_kind = 'board' AND target_id IN (?, ?)",
                (now, board_a_id, board_b_id),
            )
            # Any still-queued feed poll for a moved feed should also be refreshed
            # later; the archive above is enough because moved feeds keep their id.
            row = conn.execute(_BOARD_SELECT + " WHERE b.id = ?", (new_board_id,)).fetchone()
        assert row is not None
        return _board(row)

    # ----------------------------------------------------------- style presets

    def list_styles(self) -> list[StylePreset]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM style_presets ORDER BY is_default DESC, builtin DESC, name COLLATE NOCASE"
            ).fetchall()
        return [_style(row) for row in rows]

    def get_style(self, style_id: str) -> StylePreset:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM style_presets WHERE id = ?", (style_id,)).fetchone()
        if row is None:
            raise ServiceError("找不到这个文风方案。")
        return _style(row)

    def resolve_style(self, style_id: str = "") -> StylePreset | None:
        with self.db.read() as conn:
            row = None
            if style_id:
                row = conn.execute("SELECT * FROM style_presets WHERE id = ?", (style_id,)).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM style_presets ORDER BY is_default DESC, builtin DESC, name COLLATE NOCASE LIMIT 1"
                ).fetchone()
        return _style(row) if row is not None else None

    @staticmethod
    def _validate_style(name: str, instructions: str) -> tuple[str, str]:
        name = name.strip()
        instructions = instructions.strip()
        if not name:
            raise ServiceError("文风方案名不能为空。")
        if len(name) > 30:
            raise ServiceError("文风方案名最多 30 个字。")
        if not instructions:
            raise ServiceError("文风说明不能为空。")
        if len(instructions) > 3000:
            raise ServiceError("文风说明最多 3000 个字。")
        return name, instructions

    def create_style(self, name: str, instructions: str) -> StylePreset:
        name, instructions = self._validate_style(name, instructions)
        now = now_iso()
        style_id = new_id("sty")
        with self.db.write() as conn:
            duplicate = conn.execute(
                "SELECT 1 FROM style_presets WHERE lower(name) = lower(?)", (name,)
            ).fetchone()
            if duplicate is not None:
                raise ServiceError("已经有同名文风方案了。")
            count = int(conn.execute("SELECT COUNT(*) AS n FROM style_presets").fetchone()["n"])
            conn.execute(
                "INSERT INTO style_presets (id, name, instructions, is_default, builtin, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 0, ?, ?)",
                (style_id, name, instructions, 1 if count == 0 else 0, now, now),
            )
            row = conn.execute("SELECT * FROM style_presets WHERE id = ?", (style_id,)).fetchone()
        return _style(row)

    def update_style(self, style_id: str, name: str, instructions: str) -> None:
        name, instructions = self._validate_style(name, instructions)
        with self.db.write() as conn:
            row = conn.execute("SELECT id FROM style_presets WHERE id = ?", (style_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个文风方案。")
            duplicate = conn.execute(
                "SELECT 1 FROM style_presets WHERE lower(name) = lower(?) AND id != ?",
                (name, style_id),
            ).fetchone()
            if duplicate is not None:
                raise ServiceError("已经有同名文风方案了。")
            conn.execute(
                "UPDATE style_presets SET name = ?, instructions = ?, updated_at = ? WHERE id = ?",
                (name, instructions, now_iso(), style_id),
            )

    def set_default_style(self, style_id: str) -> None:
        with self.db.write() as conn:
            row = conn.execute("SELECT id FROM style_presets WHERE id = ?", (style_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个文风方案。")
            conn.execute("UPDATE style_presets SET is_default = 0, updated_at = ? WHERE is_default = 1", (now_iso(),))
            conn.execute(
                "UPDATE style_presets SET is_default = 1, updated_at = ? WHERE id = ?",
                (now_iso(), style_id),
            )

    def delete_style(self, style_id: str) -> None:
        with self.db.write() as conn:
            row = conn.execute("SELECT is_default FROM style_presets WHERE id = ?", (style_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个文风方案。")
            conn.execute("DELETE FROM style_presets WHERE id = ?", (style_id,))
            conn.execute("UPDATE threads SET style_id = '' WHERE style_id = ?", (style_id,))
            if int(row["is_default"]):
                replacement = conn.execute(
                    "SELECT id FROM style_presets ORDER BY builtin DESC, name COLLATE NOCASE LIMIT 1"
                ).fetchone()
                if replacement is not None:
                    conn.execute(
                        "UPDATE style_presets SET is_default = 1 WHERE id = ?", (replacement["id"],)
                    )

    def set_thread_style(self, thread_id: str, style_id: str, style_prompt: str) -> None:
        style_id = (style_id or "").strip()
        style_prompt = (style_prompt or "").strip()
        if len(style_prompt) > 2000:
            raise ServiceError("本串追加文风要求最多 2000 个字。")
        with self.db.write() as conn:
            row = conn.execute(
                "SELECT deleted_at FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                raise ServiceError("找不到这个串，它可能已经被删除。")
            if style_id:
                exists = conn.execute("SELECT 1 FROM style_presets WHERE id = ?", (style_id,)).fetchone()
                if exists is None:
                    raise ServiceError("找不到这个文风方案。")
            conn.execute(
                "UPDATE threads SET style_id = ?, style_prompt = ? WHERE id = ?",
                (style_id, style_prompt, thread_id),
            )

    # ------------------------------------------------------------ job triggers

    @staticmethod
    def _add_job(
        conn: sqlite3.Connection,
        kind: str,
        target_kind: str,
        target_id: str,
        payload: dict[str, Any] | None = None,
        run_after: str | None = None,
    ) -> str:
        job_id = new_id("job")
        now = now_iso()
        conn.execute(
            "INSERT INTO jobs (id, kind, target_kind, target_id, status, payload_json, created_at, run_after) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
            (
                job_id,
                kind,
                target_kind,
                target_id,
                json.dumps(payload or {}, ensure_ascii=False),
                now,
                run_after or now,
            ),
        )
        return job_id

    @staticmethod
    def _enqueue_growth(
        conn: sqlite3.Connection,
        thread_id: str,
        kind: str,
        *,
        run_after: str | None = None,
        advance: bool = False,
        extend_wait: bool = False,
    ) -> str:
        """At most one waiting batch per thread; new triggers merge into it.

        Manual summon (``advance``) pulls a waiting batch forward to now.
        Automatic post-reply triggers (``extend_wait``) keep pushing the batch
        to at least the new delay, so a reply never arrives too soon just
        because an older timer was almost done.
        """
        now = now_iso()
        run_after = run_after or now
        queued = conn.execute(
            "SELECT id, kind, run_after FROM jobs WHERE target_kind = 'thread' AND target_id = ? "
            "AND status = 'queued' "
            "ORDER BY created_at, rowid LIMIT 1",
            (thread_id,),
        ).fetchone()
        if queued is not None:
            if advance and (queued["run_after"] is None or queued["run_after"] > now):
                conn.execute("UPDATE jobs SET run_after = ? WHERE id = ?", (now, queued["id"]))
            if (
                extend_wait
                and queued["kind"] in ("initial_replies", "after_my_reply")
                and (queued["run_after"] is None or queued["run_after"] < run_after)
            ):
                conn.execute("UPDATE jobs SET run_after = ? WHERE id = ?", (run_after, queued["id"]))
            return str(queued["id"])
        return IslandService._add_job(conn, kind, "thread", thread_id, run_after=run_after)

    def ensure_open(
        self, thread_id: str, *, initial_delay_seconds: float | None = 0.0
    ) -> str | None:
        """Called when a thread is entered. Queues first-time generation only.

        ``initial_delay_seconds`` is None when automatic replies are switched
        off; manual summon still works. A stub is always opened immediately:
        clicking it is the act that asks for its content.

        Returns the queued job id when something new was queued.
        """
        now = now_iso()
        with self.db.write() as conn:
            thread = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if thread is None:
                raise ServiceError("找不到这个串。")
            if thread["deleted_at"] is not None:
                raise ServiceError("这个串已经被删除。")
            if thread["opened_at"] is None:
                conn.execute("UPDATE threads SET opened_at = ? WHERE id = ?", (now, thread_id))
            if thread["stage"] == "stub":
                exists = conn.execute(
                    "SELECT 1 FROM jobs WHERE kind = 'open_stub' AND target_id = ? LIMIT 1",
                    (thread_id,),
                ).fetchone()
                if exists:
                    return None
                return self._add_job(conn, "open_stub", "thread", thread_id)
            if int(thread["initial_generated"]) == 0:
                if initial_delay_seconds is None:
                    return None
                exists = conn.execute(
                    "SELECT 1 FROM jobs WHERE target_kind = 'thread' AND target_id = ? "
                    "AND status IN ('queued', 'running') AND kind IN "
                    "('initial_replies', 'after_my_reply', 'manual_summon') LIMIT 1",
                    (thread_id,),
                ).fetchone()
                if exists:
                    return None
                return self._add_job(
                    conn,
                    "initial_replies",
                    "thread",
                    thread_id,
                    run_after=_in_seconds(initial_delay_seconds, now),
                )
        return None

    def request_manual_summon(self, thread_id: str, count: int | None = None) -> str:
        if count is None:
            count = DEFAULT_SUMMON_COUNT
        if isinstance(count, bool):
            raise ServiceError("叫岛民的人数必须是整数。")
        try:
            numeric = float(count)
        except (TypeError, ValueError) as exc:
            raise ServiceError("叫岛民的人数必须是整数。") from exc
        if not numeric.is_integer():
            raise ServiceError("叫岛民的人数必须是整数。")
        count = int(numeric)
        if not 1 <= count <= MAX_REPLY_ITEMS:
            raise ServiceError(f"一次可以让 1–{MAX_REPLY_ITEMS} 位岛民写。")
        with self.db.write() as conn:
            thread = conn.execute(
                "SELECT stage, deleted_at FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if thread is None:
                raise ServiceError("找不到这个串。")
            if thread["deleted_at"] is not None:
                raise ServiceError("这个串已经被删除。")
            if thread["stage"] != "published":
                raise ServiceError("草稿还没有成形，等它被打开后再召唤。")
            job_id = self._enqueue_growth(conn, thread_id, "manual_summon", advance=True)
            row = conn.execute("SELECT payload_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
            try:
                payload = json.loads(row["payload_json"] or "{}") if row is not None else {}
            except ValueError:
                payload = {}
            payload["count"] = count
            conn.execute(
                "UPDATE jobs SET payload_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), job_id),
            )
            return job_id

    def request_speaker_continue(self, thread_id: str, post_no: int) -> str:
        """Ask one remembered islander to continue the thought in their No.N post."""
        try:
            post_no = int(post_no)
        except (TypeError, ValueError) as exc:
            raise ServiceError("要接着写的发言编号不正确。") from exc
        now = now_iso()
        with self.db.write() as conn:
            thread = conn.execute(
                "SELECT stage, deleted_at FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if thread is None or thread["deleted_at"] is not None:
                raise ServiceError("找不到这个串，它可能已经被删除。")
            if thread["stage"] != "published":
                raise ServiceError("草稿还没有成形，等它长出来再让岛民接着写。")
            post = conn.execute(
                "SELECT p.id, p.author_id, i.kind AS author_kind FROM posts p "
                "JOIN identities i ON i.id = p.author_id "
                "WHERE p.thread_id = ? AND p.no = ? AND p.deleted_at IS NULL",
                (thread_id, post_no),
            ).fetchone()
            if post is None:
                raise ServiceError("要接着写的发言不存在或已经被删除。")
            if post["author_id"] == OWNER_ID:
                raise ServiceError("这是你自己写的发言。请在自己的发帖输入框里用「接着写」续写草稿。")
            identity_id = str(post["author_id"])
            self._ensure_cast(conn, thread_id, identity_id, now)
            for row in conn.execute(
                "SELECT id, payload_json FROM jobs WHERE kind = 'speaker_continue' "
                "AND target_kind = 'thread' AND target_id = ? AND status IN ('queued', 'running')",
                (thread_id,),
            ).fetchall():
                try:
                    payload = json.loads(row["payload_json"] or "{}")
                except ValueError:
                    payload = {}
                if payload.get("identity_id") == identity_id:
                    return str(row["id"])
            return self._add_job(
                conn,
                "speaker_continue",
                "thread",
                thread_id,
                {"identity_id": identity_id, "from_no": post_no},
            )

    def get_thread_by_code(self, code: str) -> ThreadSummary:
        code = (code or "").strip().upper()
        with self.db.read() as conn:
            row = conn.execute(
                _THREAD_SELECT + " WHERE t.code = ? AND t.deleted_at IS NULL", (code,)
            ).fetchone()
        if row is None:
            raise ServiceError(f"找不到串号 {code}；它可能写错了或已经被删除。")
        return _thread(row)

    def get_report_by_code(self, code: str) -> Report:
        code = (code or "").strip().upper()
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM reports WHERE code = ?", (code,)).fetchone()
        if row is None:
            raise ServiceError(f"找不到周报号 {code}；它可能写错了。")
        return _report(row)

    def reference_candidates(self, current_thread_id: str, limit: int = 20) -> list[ThreadSummary]:
        """Recent published threads (all boards) the model may cite by code."""
        with self.db.read() as conn:
            rows = conn.execute(
                _THREAD_SELECT
                + " WHERE t.id != ? AND t.deleted_at IS NULL AND b.archived_at IS NULL "
                "AND t.stage = 'published' AND t.code IS NOT NULL "
                "ORDER BY t.last_activity_at DESC, t.created_at DESC LIMIT ?",
                (current_thread_id, limit),
            ).fetchall()
        return [_thread(row) for row in rows]

    def request_op_continue(self, thread_id: str) -> str:
        """The '楼主开始写' action: the same OP identity writes another installment."""
        with self.db.write() as conn:
            thread = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if thread is None or thread["deleted_at"] is not None:
                raise ServiceError("这个串已经被删除。")
            if thread["stage"] != "published" or thread["author_id"] is None:
                raise ServiceError("草稿还没有成形，等它长出来再让楼主写。")
            if thread["author_id"] == OWNER_ID:
                raise ServiceError("这串的楼主是「我」，直接按 r 回复就行。")
            active = conn.execute(
                "SELECT id FROM jobs WHERE kind = 'op_continue' AND target_kind = 'thread' "
                "AND target_id = ? AND status IN ('queued', 'running') ORDER BY created_at LIMIT 1",
                (thread_id,),
            ).fetchone()
            if active is not None:
                return str(active["id"])
            return self._add_job(conn, "op_continue", "thread", thread_id)

    def enqueue_stub_ideas(self, board_id: str, count: int = 2) -> str:
        count = max(1, min(3, int(count)))
        with self.db.write() as conn:
            board = conn.execute(
                "SELECT id, archived_at FROM boards WHERE id = ?", (board_id,)
            ).fetchone()
            if board is None or board["archived_at"] is not None:
                raise ServiceError("找不到这个版块。")
            existing = conn.execute(
                "SELECT id FROM jobs WHERE kind = 'stub_ideas' AND target_kind = 'board' AND target_id = ? "
                "AND status IN ('queued', 'running') ORDER BY created_at LIMIT 1",
                (board_id,),
            ).fetchone()
            if existing is not None:
                return str(existing["id"])
            return self._add_job(conn, "stub_ideas", "board", board_id, {"count": count})

    def retry_last_failed(self, thread_id: str) -> str | None:
        with self.db.write() as conn:
            thread = conn.execute(
                "SELECT deleted_at FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if thread is None or thread["deleted_at"] is not None:
                return None
            active = conn.execute(
                "SELECT id FROM jobs WHERE target_kind = 'thread' AND target_id = ? "
                "AND status IN ('queued', 'running') LIMIT 1",
                (thread_id,),
            ).fetchone()
            if active is not None:
                return str(active["id"])
            failed = conn.execute(
                "SELECT id FROM jobs WHERE target_kind = 'thread' AND target_id = ? AND status = 'failed' "
                "ORDER BY finished_at DESC, created_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
            if failed is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = 'queued', error = NULL, started_at = NULL, finished_at = NULL, "
                "run_after = ? "
                "WHERE id = ?",
                (now_iso(), failed["id"]),
            )
            return str(failed["id"])

    # ---------------------------------------------------------------- job reads

    def claim_next_job(self, now: str | None = None) -> Job | None:
        now = now or now_iso()
        with self.db.write() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' AND (run_after IS NULL OR run_after <= ?) "
                "ORDER BY COALESCE(run_after, created_at), created_at, rowid LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = 'running', started_at = ?, attempts = attempts + 1 WHERE id = ?",
                (now_iso(), row["id"]),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        return _job(row) if row is not None else None

    def fail_job(self, job_id: str, error: str) -> None:
        with self.db.write() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                (error[:4000], now_iso(), job_id),
            )

    def recover_interrupted_jobs(self) -> int:
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status = 'queued', started_at = NULL WHERE status = 'running'"
            )
            return int(cur.rowcount or 0)

    def has_queued_jobs(self) -> bool:
        with self.db.read() as conn:
            return conn.execute("SELECT 1 FROM jobs WHERE status = 'queued' LIMIT 1").fetchone() is not None

    def has_due_jobs(self, now: str | None = None) -> bool:
        now = now or now_iso()
        with self.db.read() as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM jobs WHERE status = 'queued' AND (run_after IS NULL OR run_after <= ?) LIMIT 1",
                    (now,),
                ).fetchone()
                is not None
            )

    def get_job(self, job_id: str) -> Job | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job(row) if row is not None else None

    def jobs_for_target(self, target_id: str, limit: int = 30) -> list[Job]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE target_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (target_id, limit),
            ).fetchall()
        return [_job(row) for row in rows]

    def thread_job_state(self, thread_id: str, now: str | None = None) -> ThreadJobState:
        """Running / due / waiting jobs and the latest failure for a thread."""
        now = now or now_iso()
        jobs = self.jobs_for_target(thread_id)
        state = ThreadJobState()
        state.running = sum(1 for job in jobs if job.status == "running")
        latest_terminal = next((job for job in jobs if job.status in ("done", "failed")), None)
        state.failed = (
            latest_terminal
            if latest_terminal is not None and latest_terminal.status == "failed"
            else None
        )
        for job in jobs:
            if job.status != "queued":
                continue
            if job.run_after and job.run_after > now:
                state.waiting += 1
                if state.next_due_at is None or job.run_after < state.next_due_at:
                    state.next_due_at = job.run_after
            else:
                state.due += 1
        return state

    # ------------------------------------------------------------ identities

    def get_identity(self, identity_id: str) -> Identity:
        with self.db.read() as conn:
            row = conn.execute(_IDENTITY_SELECT + " WHERE i.id = ?", (identity_id,)).fetchone()
        if row is None:
            raise ServiceError("找不到这个岛民。")
        return _identity(row)

    def list_residents(self) -> list[Identity]:
        with self.db.read() as conn:
            rows = conn.execute(
                _IDENTITY_SELECT + " WHERE i.kind = 'resident' AND i.state = 'active' ORDER BY i.created_at"
            ).fetchall()
        return [_identity(row) for row in rows]

    def list_identities_in_thread(self, thread_id: str) -> list[Identity]:
        with self.db.read() as conn:
            rows = conn.execute(
                _IDENTITY_SELECT
                + " JOIN thread_cast c ON c.identity_id = i.id "
                "WHERE c.thread_id = ? AND i.kind != 'owner' ORDER BY c.first_spoke_at, i.created_at",
                (thread_id,),
            ).fetchall()
        return [_identity(row) for row in rows]

    def list_thread_cast(self, thread_id: str) -> list[ThreadCastMember]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT c.thread_id, c.identity_id, c.memory, c.first_spoke_at, c.last_spoke_at, "
                "i.code AS code, i.kind AS kind, "
                "(SELECT COUNT(*) FROM posts p WHERE p.thread_id = c.thread_id "
                "AND p.author_id = c.identity_id AND p.deleted_at IS NULL) AS post_count, "
                "CASE WHEN t.author_id = c.identity_id THEN 1 ELSE 0 END AS is_op, "
                "pr.target_no AS pending_target_no "
                "FROM thread_cast c JOIN identities i ON i.id = c.identity_id "
                "JOIN threads t ON t.id = c.thread_id "
                "LEFT JOIN thread_pending_replies pr "
                "ON pr.thread_id = c.thread_id AND pr.identity_id = c.identity_id "
                "WHERE c.thread_id = ? AND i.kind != 'owner' AND t.deleted_at IS NULL "
                "ORDER BY c.first_spoke_at, i.created_at",
                (thread_id,),
            ).fetchall()
        return [_cast(row) for row in rows]

    def get_history(self, identity_id: str) -> list[HistoryItem]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT p.thread_id, t.title AS thread_title, b.name AS board_name, p.no, p.body, p.created_at "
                "FROM posts p JOIN threads t ON t.id = p.thread_id JOIN boards b ON b.id = t.board_id "
                "WHERE p.author_id = ? AND p.deleted_at IS NULL AND t.deleted_at IS NULL "
                "AND b.archived_at IS NULL ORDER BY p.created_at DESC, p.no DESC",
                (identity_id,),
            ).fetchall()
        return [
            HistoryItem(
                thread_id=row["thread_id"],
                thread_title=row["thread_title"],
                board_name=row["board_name"],
                no=row["no"],
                body=row["body"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def promote_identity(self, identity_id: str) -> None:
        """The owner's 'keep this voice' action: ephemeral becomes a resident."""
        now = now_iso()
        with self.db.write() as conn:
            row = conn.execute("SELECT * FROM identities WHERE id = ?", (identity_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个岛民。")
            if row["kind"] == "owner":
                raise ServiceError("「我」不能变成岛民。")
            if row["kind"] == "resident":
                return
            board_row = conn.execute(
                "SELECT b.name FROM posts p JOIN threads t ON t.id = p.thread_id JOIN boards b ON b.id = t.board_id "
                "WHERE p.author_id = ? ORDER BY p.created_at LIMIT 1",
                (identity_id,),
            ).fetchone()
            persona_row = conn.execute(
                "SELECT op_persona FROM threads WHERE author_id = ? AND op_persona != '' "
                "ORDER BY last_activity_at DESC LIMIT 1",
                (identity_id,),
            ).fetchone()
            cast_memory_row = conn.execute(
                "SELECT c.memory FROM thread_cast c JOIN threads t ON t.id = c.thread_id "
                "WHERE c.identity_id = ? AND c.memory != '' ORDER BY c.last_spoke_at DESC LIMIT 1",
                (identity_id,),
            ).fetchone()
            conn.execute(
                "UPDATE identities SET kind = 'resident', state = 'active', retired_at = NULL WHERE id = ?",
                (identity_id,),
            )
            exists = conn.execute(
                "SELECT 1 FROM resident_profiles WHERE identity_id = ?", (identity_id,)
            ).fetchone()
            if exists is None:
                interests = [board_row["name"]] if board_row is not None else []
                if persona_row is not None:
                    initial_bio = str(persona_row["op_persona"]).strip()[:800]
                elif cast_memory_row is not None:
                    initial_bio = str(cast_memory_row["memory"]).strip()[:800]
                else:
                    initial_bio = ""
                conn.execute(
                    "INSERT INTO resident_profiles (identity_id, bio, traits_json, voice, interests_json, memory_md, updated_at) "
                    "VALUES (?, ?, '[]', '', ?, '', ?)",
                    (identity_id, initial_bio, json.dumps(interests, ensure_ascii=False), now),
                )

    def update_resident_profile(
        self,
        identity_id: str,
        *,
        bio: str,
        traits: list[str],
        voice: str,
        interests: list[str],
        memory_md: str,
    ) -> None:
        def clean(values: list[str], limit: int = 30) -> list[str]:
            out: list[str] = []
            for value in values:
                value = value.strip()
                if value and value not in out:
                    out.append(value[:limit])
            return out[:12]

        with self.db.write() as conn:
            row = conn.execute("SELECT kind FROM identities WHERE id = ?", (identity_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到这个岛民。")
            if row["kind"] != "resident":
                raise ServiceError("只有常驻岛民才有档案。")
            conn.execute(
                "INSERT OR IGNORE INTO resident_profiles (identity_id, updated_at) VALUES (?, ?)",
                (identity_id, now_iso()),
            )
            conn.execute(
                "UPDATE resident_profiles SET bio = ?, traits_json = ?, voice = ?, interests_json = ?, "
                "memory_md = ?, updated_at = ? WHERE identity_id = ?",
                (
                    bio.strip()[:800],
                    json.dumps(clean(traits), ensure_ascii=False),
                    voice.strip()[:400],
                    json.dumps(clean(interests), ensure_ascii=False),
                    memory_md.strip()[:4000],
                    now_iso(),
                    identity_id,
                ),
            )

    # ------------------------------------------------------- me and history

    def record_visit(self, thread_id: str) -> None:
        now = now_iso()
        with self.db.write() as conn:
            exists = conn.execute(
                "SELECT 1 FROM threads WHERE id = ? AND deleted_at IS NULL", (thread_id,)
            ).fetchone()
            if exists is None:
                return
            conn.execute(
                "INSERT INTO thread_visits (thread_id, last_viewed_at, view_count) VALUES (?, ?, 1) "
                "ON CONFLICT(thread_id) DO UPDATE SET last_viewed_at = excluded.last_viewed_at, "
                "view_count = thread_visits.view_count + 1",
                (thread_id, now),
            )

    def get_visit_history(self, limit: int = 200) -> list[VisitItem]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT tv.thread_id, t.title AS thread_title, b.name AS board_name, "
                "tv.last_viewed_at AS visited_at, tv.view_count, "
                "(SELECT COUNT(*) FROM posts p WHERE p.thread_id = t.id AND p.deleted_at IS NULL) AS post_count "
                "FROM thread_visits tv JOIN threads t ON t.id = tv.thread_id "
                "JOIN boards b ON b.id = t.board_id "
                "WHERE t.deleted_at IS NULL AND b.archived_at IS NULL "
                "ORDER BY tv.last_viewed_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            VisitItem(
                thread_id=row["thread_id"],
                thread_title=row["thread_title"],
                board_name=row["board_name"],
                visited_at=row["visited_at"],
                view_count=int(row["view_count"]),
                reply_count=max(0, int(row["post_count"]) - 1),
            )
            for row in rows
        ]

    def list_my_threads(self, limit: int = 200) -> list[ThreadSummary]:
        with self.db.read() as conn:
            rows = conn.execute(
                _THREAD_SELECT
                + " WHERE t.author_id = ? AND t.deleted_at IS NULL AND b.archived_at IS NULL "
                "ORDER BY t.last_activity_at DESC, t.created_at DESC LIMIT ?",
                (OWNER_ID, limit),
            ).fetchall()
        return [_thread(row) for row in rows]

    def list_my_replies(self, limit: int = 500) -> list[HistoryItem]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT p.thread_id, t.title AS thread_title, b.name AS board_name, p.no, p.body, p.created_at "
                "FROM posts p JOIN threads t ON t.id = p.thread_id JOIN boards b ON b.id = t.board_id "
                "WHERE p.author_id = ? AND p.no > 1 AND p.deleted_at IS NULL AND t.deleted_at IS NULL "
                "AND b.archived_at IS NULL ORDER BY p.created_at DESC, p.no DESC LIMIT ?",
                (OWNER_ID, limit),
            ).fetchall()
        return [
            HistoryItem(
                thread_id=row["thread_id"],
                thread_title=row["thread_title"],
                board_name=row["board_name"],
                no=row["no"],
                body=row["body"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def my_stats(self) -> dict[str, int]:
        with self.db.read() as conn:
            thread_count = conn.execute(
                "SELECT COUNT(*) AS n FROM threads t JOIN boards b ON b.id = t.board_id "
                "WHERE t.author_id = ? AND t.deleted_at IS NULL AND b.archived_at IS NULL",
                (OWNER_ID,),
            ).fetchone()["n"]
            reply_count = conn.execute(
                "SELECT COUNT(*) AS n FROM posts p JOIN threads t ON t.id = p.thread_id "
                "JOIN boards b ON b.id = t.board_id WHERE p.author_id = ? AND p.no > 1 "
                "AND p.deleted_at IS NULL AND t.deleted_at IS NULL AND b.archived_at IS NULL",
                (OWNER_ID,),
            ).fetchone()["n"]
            resident_count = conn.execute(
                "SELECT COUNT(*) AS n FROM identities WHERE kind = 'resident'"
            ).fetchone()["n"]
            visited_count = conn.execute(
                "SELECT COUNT(*) AS n FROM thread_visits tv JOIN threads t ON t.id = tv.thread_id "
                "JOIN boards b ON b.id = t.board_id WHERE t.deleted_at IS NULL AND b.archived_at IS NULL"
            ).fetchone()["n"]
        return {
            "threads": int(thread_count),
            "replies": int(reply_count),
            "residents": int(resident_count),
            "visited": int(visited_count),
        }

    # -------------------------------------------------------------- RSS feeds

    @staticmethod
    def _feed(row: sqlite3.Row) -> Feed:
        return Feed(
            id=row["id"],
            board_id=row["board_id"],
            url=row["url"],
            title=row["title"],
            site_url=row["site_url"],
            enabled=int(row["enabled"]),
            last_checked_at=row["last_checked_at"],
            last_success_at=row["last_success_at"],
            last_error=row["last_error"],
            created_at=row["created_at"],
            item_count=int(row["item_count"]) if "item_count" in row.keys() else 0,
        )

    def list_feeds(self, board_id: str | None = None) -> list[Feed]:
        with self.db.read() as conn:
            sql = (
                "SELECT f.*, (SELECT COUNT(*) FROM feed_items fi WHERE fi.feed_id = f.id) AS item_count "
                "FROM feeds f "
            )
            params: tuple[Any, ...] = ()
            if board_id is not None:
                sql += "WHERE f.board_id = ? "
                params = (board_id,)
            sql += "ORDER BY f.created_at, f.rowid"
            rows = conn.execute(sql, params).fetchall()
        return [self._feed(row) for row in rows]

    def get_feed(self, feed_id: str) -> Feed:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT f.*, (SELECT COUNT(*) FROM feed_items fi WHERE fi.feed_id = f.id) AS item_count "
                "FROM feeds f WHERE f.id = ?",
                (feed_id,),
            ).fetchone()
        if row is None:
            raise ServiceError("找不到这个订阅源。")
        return self._feed(row)

    def add_feed(self, board_id: str, url: str) -> Feed:
        url = url.strip()
        if not url:
            raise ServiceError(" RSS 地址不能为空。".strip())
        if not url.startswith(("http://", "https://")):
            raise ServiceError("RSS 地址需要以 http:// 或 https:// 开头。")
        if len(url) > 1000:
            raise ServiceError("RSS 地址太长了。")
        with self.db.write() as conn:
            board = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            if board is None:
                raise ServiceError("找不到这个版块。")
            if board["kind"] != "news":
                raise ServiceError("订阅源只接受放进「新闻」版块。")
            duplicate = conn.execute("SELECT 1 FROM feeds WHERE url = ?", (url,)).fetchone()
            if duplicate is not None:
                raise ServiceError("这个订阅源已经添加过了。")
            feed_id = new_id("feed")
            conn.execute(
                "INSERT INTO feeds (id, board_id, url, created_at) VALUES (?, ?, ?, ?)",
                (feed_id, board_id, url, now_iso()),
            )
            row = conn.execute(
                "SELECT f.*, 0 AS item_count FROM feeds f WHERE f.id = ?", (feed_id,)
            ).fetchone()
        return self._feed(row)

    def remove_feed(self, feed_id: str) -> None:
        with self.db.write() as conn:
            exists = conn.execute("SELECT 1 FROM feeds WHERE id = ?", (feed_id,)).fetchone()
            if exists is None:
                raise ServiceError("找不到这个订阅源。")
            conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))

    # ------------------------------------------------------------ apply bundles

    def apply_bundle(
        self,
        job: Job,
        bundle: Any,
        *,
        usage: dict[str, Any] | None = None,
        model: str | None = None,
        prompt_version: str | None = None,
    ) -> None:
        """Validate against live data and write content + job state atomically."""
        with self.db.write() as conn:
            if job.kind in ("initial_replies", "after_my_reply", "manual_summon", "speaker_continue"):
                if not isinstance(bundle, RepliesBundle):
                    raise BundleError("这个任务需要 kind=replies 的动作包。")
                self._apply_replies(conn, job, bundle, usage, model, prompt_version)
            elif job.kind == "open_stub":
                if not isinstance(bundle, ThreadOpenBundle):
                    raise BundleError("这个任务需要 kind=thread_open 的动作包。")
                self._apply_thread_open(conn, job, bundle, usage, model, prompt_version)
            elif job.kind == "stub_ideas":
                if not isinstance(bundle, ThreadStubBundle):
                    raise BundleError("这个任务需要 kind=thread_stub 的动作包。")
                self._apply_thread_stubs(conn, job, bundle, usage, model, prompt_version)
            elif job.kind == "board_prompt":
                if not isinstance(bundle, BoardPromptBundle):
                    raise BundleError("这个任务需要 kind=board_prompt 的动作包。")
                self._apply_board_prompt(conn, job, bundle, usage, model, prompt_version)
            elif job.kind == "op_continue":
                if not isinstance(bundle, OpContinueBundle):
                    raise BundleError("这个任务需要 kind=op_continue 的动作包。")
                self._apply_op_continue(conn, job, bundle, usage, model, prompt_version)
            elif job.kind == "weekly_report":
                if not isinstance(bundle, WeeklyReportBundle):
                    raise BundleError("这个任务需要 kind=weekly_report 的动作包。")
                self._apply_weekly_report(conn, job, bundle, usage, model, prompt_version)
            else:
                raise BundleError(f"未知任务类型：{job.kind}")

    def _mark_job_done(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        conn.execute(
            "UPDATE jobs SET status = 'done', error = NULL, finished_at = ?, usage_json = ?, "
            "model = COALESCE(?, model), prompt_version = COALESCE(?, prompt_version) WHERE id = ?",
            (
                now_iso(),
                json.dumps(usage, ensure_ascii=False) if usage is not None else None,
                model,
                prompt_version,
                job_id,
            ),
        )

    @staticmethod
    def _resident_count(speakers: list[Any]) -> int:
        return sum(1 for speaker in speakers if isinstance(speaker, ResidentSpeaker))

    @staticmethod
    def _allocate_code(conn: sqlite3.Connection) -> str:
        for _ in range(1000):
            code = "".join(secrets.choice(string.ascii_lowercase) for _ in range(6))
            exists = conn.execute("SELECT 1 FROM identities WHERE code = ?", (code,)).fetchone()
            if exists is None:
                return code
        raise ServiceError("无法分配新的岛民代号。")

    @staticmethod
    def _allocate_thread_code(conn: sqlite3.Connection) -> str:
        for _ in range(1000):
            code = new_thread_code()
            exists = conn.execute("SELECT 1 FROM threads WHERE code = ?", (code,)).fetchone()
            if exists is None:
                return code
        raise ServiceError("无法分配新的串号。")

    @staticmethod
    def _allocate_report_code(conn: sqlite3.Connection) -> str:
        for _ in range(1000):
            code = new_report_code()
            clash_thread = conn.execute("SELECT 1 FROM threads WHERE code = ?", (code,)).fetchone()
            clash_report = conn.execute("SELECT 1 FROM reports WHERE code = ?", (code,)).fetchone()
            if clash_thread is None and clash_report is None:
                return code
        raise ServiceError("无法分配新的周报号。")

    @staticmethod
    def _remember_cast(
        conn: sqlite3.Connection,
        thread_id: str,
        identity_id: str,
        now: str,
        *,
        memory: str | None = None,
    ) -> None:
        """Remember an islander inside this thread, preserving/updating its memory."""
        identity = conn.execute("SELECT kind FROM identities WHERE id = ?", (identity_id,)).fetchone()
        if identity is None or identity["kind"] == "owner":
            return
        memory_text = (memory or "").strip()[:400]
        conn.execute(
            "INSERT INTO thread_cast (thread_id, identity_id, memory, first_spoke_at, last_spoke_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(thread_id, identity_id) DO UPDATE SET "
            "last_spoke_at = excluded.last_spoke_at, "
            "memory = CASE WHEN excluded.memory != '' THEN excluded.memory ELSE thread_cast.memory END",
            (thread_id, identity_id, memory_text, now, now),
        )

    @staticmethod
    def _ensure_cast(
        conn: sqlite3.Connection, thread_id: str, identity_id: str, now: str
    ) -> None:
        identity = conn.execute("SELECT kind FROM identities WHERE id = ?", (identity_id,)).fetchone()
        if identity is None or identity["kind"] == "owner":
            return
        conn.execute(
            "INSERT OR IGNORE INTO thread_cast "
            "(thread_id, identity_id, memory, first_spoke_at, last_spoke_at) VALUES (?, ?, '', ?, ?)",
            (thread_id, identity_id, now, now),
        )

    @staticmethod
    def _pending_rows(conn: sqlite3.Connection, thread_id: str) -> list[sqlite3.Row]:
        # Drop stale entries whose target owner post has since been deleted.
        conn.execute(
            "DELETE FROM thread_pending_replies WHERE thread_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM posts p WHERE p.thread_id = thread_pending_replies.thread_id "
            "AND p.no = thread_pending_replies.target_no AND p.deleted_at IS NULL)",
            (thread_id,),
        )
        return conn.execute(
            "SELECT pr.thread_id, pr.identity_id, pr.target_no, pr.created_at, "
            "i.code AS code, i.kind AS kind, i.state AS state "
            "FROM thread_pending_replies pr JOIN identities i ON i.id = pr.identity_id "
            "WHERE pr.thread_id = ? ORDER BY pr.created_at, pr.rowid",
            (thread_id,),
        ).fetchall()

    @property
    def images_dir(self) -> Path:
        return self.db.path.parent / "images"

    def _attach_image(self, conn: sqlite3.Connection, post_id: str, image_path: str, now: str) -> str:
        stored = store_image(self.images_dir, image_path)
        attachment_id = new_id("att")
        conn.execute(
            "INSERT INTO attachments (id, post_id, filename, stored_name, mime, size, sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                attachment_id,
                post_id,
                stored.filename,
                stored.stored_name,
                stored.mime,
                stored.size,
                stored.sha256,
                now,
            ),
        )
        return attachment_id

    def data_url_for_attachment(self, attachment: Attachment) -> str:
        return image_data_url(self.images_dir, attachment.stored_name, attachment.mime)

    def _resolve_speaker(
        self,
        conn: sqlite3.Connection,
        speaker: Any,
        now: str,
        *,
        thread_id: str | None = None,
    ) -> str:
        if isinstance(speaker, NewSpeaker):
            identity_id = new_id("idm")
            code = self._allocate_code(conn)
            conn.execute(
                "INSERT INTO identities (id, code, kind, state, created_at, retired_at) "
                "VALUES (?, ?, 'ephemeral', 'retired', ?, ?)",
                (identity_id, code, now, now),
            )
            return identity_id
        if isinstance(speaker, ResidentSpeaker):
            row = conn.execute(
                "SELECT id, kind, state FROM identities WHERE code = ?", (speaker.code,)
            ).fetchone()
            if row is None or row["kind"] != "resident":
                raise BundleError(f"常驻岛民代号不在名册中：{speaker.code}")
            if row["state"] != "active":
                raise BundleError(f"常驻岛民当前不可发言：{speaker.code}")
            return str(row["id"])
        if isinstance(speaker, CastSpeaker):
            if not thread_id:
                raise BundleError("还没有记住哪一位是本串岛民；这里不能用 cast。")
            row = conn.execute(
                "SELECT i.id, i.kind, i.state FROM identities i "
                "JOIN thread_cast c ON c.identity_id = i.id "
                "WHERE c.thread_id = ? AND i.code = ?",
                (thread_id, speaker.code),
            ).fetchone()
            if row is None:
                raise BundleError(f"{speaker.code} 不是本串记住的岛民；只能用本串【岛民】列表中的 cast 代号。")
            if row["kind"] != "ephemeral":
                raise BundleError(f"{speaker.code} 已经是常驻岛民，请改用 resident。")
            return str(row["id"])
        raise BundleError("无法识别的发言者类型。")

    @staticmethod
    def _resolve_ref(token: str, ref_to_no: dict[str, int], existing_numbers: set[int]) -> int:
        if token == "op":
            return 1
        if token in ref_to_no:
            return ref_to_no[token]
        match = re.fullmatch(r"no:(\d+)", token)
        if match and int(match.group(1)) in existing_numbers:
            return int(match.group(1))
        raise BundleError(f"引用找不到对应楼层：{token}")

    def _record_body_references(
        self,
        conn: sqlite3.Connection,
        post_id: str,
        thread_id: str,
        body: str,
        *,
        strict: bool,
    ) -> None:
        """Resolve inline >>CODE, >>CODE/No.N and >>No.N references."""
        for match in re.finditer(
            r">>(?:([A-Z0-9]{8})(?:/No\.(\d+))?|No\.(\d+))", body or ""
        ):
            if match.group(3):
                target_thread_id = thread_id
                target_no = int(match.group(3))
            else:
                code = match.group(1)
                row = conn.execute(
                    "SELECT id FROM threads WHERE code = ? AND deleted_at IS NULL", (code,)
                ).fetchone()
                if row is None:
                    report_row = conn.execute(
                        "SELECT id FROM reports WHERE code = ?", (code,)
                    ).fetchone()
                    if report_row is not None:
                        if match.group(2):
                            if strict:
                                raise BundleError(f"周报没有楼层，不能用 >>{code}/No.N：{match.group(0)}")
                            continue
                        conn.execute(
                            "INSERT OR IGNORE INTO report_citations (post_id, report_id) VALUES (?, ?)",
                            (post_id, report_row["id"]),
                        )
                        continue
                    if strict:
                        raise BundleError(f"正文引用了不存在的串号或周报号：>>{code}")
                    continue
                target_thread_id = str(row["id"])
                target_no = int(match.group(2)) if match.group(2) else 1
            exists = conn.execute(
                "SELECT 1 FROM posts WHERE thread_id = ? AND no = ? AND deleted_at IS NULL",
                (target_thread_id, target_no),
            ).fetchone()
            if exists is None:
                if strict:
                    raise BundleError(f"正文引用的楼层不存在：{match.group(0)}")
                continue
            conn.execute(
                "INSERT OR IGNORE INTO quotes (post_id, quoted_thread_id, quoted_no) VALUES (?, ?, ?)",
                (post_id, target_thread_id, target_no),
            )

    def _insert_reply_items(
        self,
        conn: sqlite3.Connection,
        *,
        thread_id: str,
        items: list[ReplyItem],
        existing_numbers: set[int],
        next_no: int,
        job: Job,
        now: str,
    ) -> list[dict[str, Any]]:
        ref_to_no = {item.ref: next_no + i for i, item in enumerate(items)}
        inserted: list[dict[str, Any]] = []
        for offset, item in enumerate(items):
            if item.reply_to == item.ref:
                raise BundleError(f"回复不能引用自己：{item.ref}")
            author_id = self._resolve_speaker(conn, item.speaker, now, thread_id=thread_id)
            reply_to = (
                self._resolve_ref(item.reply_to, ref_to_no, existing_numbers)
                if item.reply_to is not None
                else None
            )
            quote_nos = [self._resolve_ref(token, ref_to_no, existing_numbers) for token in item.quotes]
            post_id = new_id("pst")
            conn.execute(
                "INSERT INTO posts (id, thread_id, no, author_id, body, reply_to_no, stance, reason, origin, job_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ai', ?, ?)",
                (
                    post_id,
                    thread_id,
                    next_no + offset,
                    author_id,
                    item.body,
                    reply_to,
                    item.stance,
                    item.reason,
                    job.id,
                    now,
                ),
            )
            for quoted_no in sorted(set(quote_nos)):
                conn.execute(
                    "INSERT OR IGNORE INTO quotes (post_id, quoted_thread_id, quoted_no) VALUES (?, ?, ?)",
                    (post_id, thread_id, quoted_no),
                )
            self._record_body_references(conn, post_id, thread_id, item.body, strict=True)
            self._remember_cast(conn, thread_id, author_id, now, memory=item.memory)
            inserted.append(
                {
                    "post_id": post_id,
                    "no": next_no + offset,
                    "author_id": author_id,
                    "reply_to": reply_to,
                    "speaker": item.speaker,
                }
            )
        return inserted

    def _apply_replies(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: RepliesBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        if bundle.thread != job.target_id:
            raise BundleError("动作包的 thread 与任务目标不一致。")
        thread = conn.execute("SELECT * FROM threads WHERE id = ?", (bundle.thread,)).fetchone()
        if thread is None:
            raise BundleError("目标串不存在。")
        if thread["deleted_at"] is not None:
            raise BundleError("目标串已被删除。")
        if thread["stage"] != "published":
            raise BundleError("目标串还是草稿，不能追加回复。")
        try:
            payload = json.loads(job.payload_json or "{}")
        except ValueError:
            payload = {}
        pending = [] if job.kind == "speaker_continue" else self._pending_rows(conn, job.target_id)
        resident_cap = MAX_RESIDENT_PER_BATCH + sum(1 for row in pending if row["kind"] == "resident")
        if self._resident_count([item.speaker for item in bundle.items]) > resident_cap:
            raise BundleError(
                f"一批回复最多只能有 {resident_cap} 位常驻岛民（含必须回应的岛民）。"
            )
        existing = {
            int(row["no"])
            for row in conn.execute("SELECT no FROM posts WHERE thread_id = ?", (job.target_id,)).fetchall()
        }
        if not existing:
            raise BundleError("目标串还没有一楼。")
        cast_before = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM thread_cast WHERE thread_id = ?", (job.target_id,)
            ).fetchone()["n"]
        )
        if job.kind == "speaker_continue":
            if not payload.get("identity_id") or not payload.get("from_no"):
                raise BundleError("「接着写」任务缺少目标岛民或原楼号。")
            if len(bundle.items) != 1:
                raise BundleError("「接着写」一次只写一条发言。")
            if isinstance(bundle.items[0].speaker, NewSpeaker):
                raise BundleError("「接着写」不能换成一个新岛民；必须用原岛民的代号。")
        now = now_iso()
        inserted = self._insert_reply_items(
            conn,
            thread_id=job.target_id,
            items=bundle.items,
            existing_numbers=existing,
            next_no=max(existing) + 1,
            job=job,
            now=now,
        )
        if job.kind == "speaker_continue":
            target_identity = str(payload.get("identity_id"))
            from_no = int(payload.get("from_no"))
            row = inserted[0]
            if row["author_id"] != target_identity:
                raise BundleError("「接着写」必须由原来那位岛民发言，不能换人。")
            if row["reply_to"] != from_no:
                raise BundleError(f"「接着写」必须以 No.{from_no} 为回复对象：reply_to 填 \"no:{from_no}\"。")
        else:
            for pending_row in pending:
                target_identity = str(pending_row["identity_id"])
                target_no = int(pending_row["target_no"])
                if not any(
                    item["author_id"] == target_identity and item["reply_to"] == target_no
                    for item in inserted
                ):
                    if pending_row["kind"] == "resident":
                        speaker_hint = '{"type":"resident","code":"%s"}' % pending_row["code"]
                    else:
                        speaker_hint = '{"type":"cast","code":"%s"}' % pending_row["code"]
                    raise BundleError(
                        f"【必须回应】{pending_row['code']} 正等着「我」在 No.{target_no} 的回复。"
                        f"请在 items 中加入一条 as={speaker_hint}、reply_to=\"no:{target_no}\" 的回复。"
                    )
            if job.kind == "after_my_reply" and not pending and cast_before > 0:
                if all(isinstance(item.speaker, NewSpeaker) for item in bundle.items):
                    raise BundleError(
                        "本串已经有记住的岛民了；回复「我」时至少让一位 cast 或 resident 用原代号接话，不要全部用 new。"
                    )
            for pending_row in pending:
                conn.execute(
                    "DELETE FROM thread_pending_replies WHERE thread_id = ? AND identity_id = ? AND target_no = ?",
                    (job.target_id, pending_row["identity_id"], pending_row["target_no"]),
                )
        conn.execute(
            "UPDATE threads SET last_activity_at = ?, initial_generated = 1 WHERE id = ?",
            (now, job.target_id),
        )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)

    def _apply_thread_open(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: ThreadOpenBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        if bundle.thread != job.target_id:
            raise BundleError("动作包的 thread 与任务目标不一致。")
        thread = conn.execute("SELECT * FROM threads WHERE id = ?", (bundle.thread,)).fetchone()
        if thread is None:
            raise BundleError("目标草稿不存在。")
        if thread["deleted_at"] is not None:
            raise BundleError("目标草稿已被删除。")
        if thread["stage"] != "stub":
            raise BundleError("目标串已经不是草稿了。")
        speakers = [bundle.speaker] + [item.speaker for item in bundle.replies]
        if self._resident_count(speakers) > MAX_RESIDENT_PER_BATCH:
            raise BundleError(f"一批里最多只能有 {MAX_RESIDENT_PER_BATCH} 位常驻岛民。")
        now = now_iso()
        author_id = self._resolve_speaker(conn, bundle.speaker, now)
        op_id = new_id("pst")
        conn.execute(
            "INSERT INTO posts (id, thread_id, no, author_id, body, origin, job_id, created_at) "
            "VALUES (?, ?, 1, ?, ?, 'ai', ?, ?)",
            (op_id, job.target_id, author_id, bundle.body, job.id, now),
        )
        self._record_body_references(conn, op_id, job.target_id, bundle.body, strict=True)
        self._remember_cast(conn, job.target_id, author_id, now)
        conn.execute(
            "UPDATE threads SET author_id = ?, stage = 'published', initial_generated = 1, "
            "opened_at = COALESCE(opened_at, ?), last_activity_at = ? WHERE id = ?",
            (author_id, now, now, job.target_id),
        )
        if bundle.replies:
            self._insert_reply_items(
                conn,
                thread_id=job.target_id,
                items=bundle.replies,
                existing_numbers={1},
                next_no=2,
                job=job,
                now=now,
            )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)

    def _apply_thread_stubs(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: ThreadStubBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        board = conn.execute("SELECT * FROM boards WHERE id = ?", (job.target_id,)).fetchone()
        if board is None:
            raise BundleError("目标版块不存在。")
        if board["archived_at"] is not None:
            raise BundleError("目标版块已被归档。")
        if bundle.board != board["slug"]:
            raise BundleError(f"board 必须是当前版块的 slug：{board['slug']}")
        now = now_iso()
        for item in bundle.items:
            code = self._allocate_thread_code(conn)
            conn.execute(
                "INSERT INTO threads (id, board_id, title, hook, author_id, origin, stage, initial_generated, "
                "created_at, last_activity_at, code) VALUES (?, ?, ?, ?, NULL, 'ai', 'stub', 0, ?, ?, ?)",
                (new_id("th"), job.target_id, item.title, item.hook, now, now, code),
            )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)

    def _apply_board_prompt(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: BoardPromptBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        board = conn.execute("SELECT * FROM boards WHERE id = ?", (job.target_id,)).fetchone()
        if board is None:
            raise BundleError("目标版块不存在。")
        if board["archived_at"] is not None:
            self._mark_job_done(conn, job.id, usage, model, prompt_version)
            return
        if bundle.board != board["slug"]:
            raise BundleError(f"board 必须是当前版块的 slug：{board['slug']}")
        try:
            force = bool(json.loads(job.payload_json or "{}").get("force"))
        except ValueError:
            force = False
        if board["prompt_source"] == "manual" and not force:
            # The owner wrote a prompt while this auto job was in flight.
            # Never overwrite a hand-written voice with an AI draft.
            self._mark_job_done(conn, job.id, usage, model, prompt_version)
            return
        now = now_iso()
        conn.execute(
            "UPDATE boards SET system_prompt = ?, prompt_source = 'ai', prompt_updated_at = ? WHERE id = ?",
            (bundle.system_prompt.strip()[:4000], now, job.target_id),
        )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)

    def _apply_op_continue(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: OpContinueBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        """Insert another post by the OP's existing identity (never a new code)."""
        if bundle.thread != job.target_id:
            raise BundleError("动作包的 thread 与任务目标不一致。")
        thread = conn.execute("SELECT * FROM threads WHERE id = ?", (bundle.thread,)).fetchone()
        if thread is None or thread["deleted_at"] is not None:
            raise BundleError("目标串不存在或已被删除。")
        if thread["stage"] != "published" or thread["author_id"] is None:
            raise BundleError("目标串还没有成形，没有楼主可续写。")
        if thread["author_id"] == OWNER_ID:
            raise BundleError("这串的楼主是「我」，不适用 AI 续写。")
        now = now_iso()
        next_no = int(
            conn.execute(
                "SELECT COALESCE(MAX(no), 0) + 1 AS n FROM posts WHERE thread_id = ?", (job.target_id,)
            ).fetchone()["n"]
        )
        post_id = new_id("pst")
        conn.execute(
            "INSERT INTO posts (id, thread_id, no, author_id, body, origin, job_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'ai', ?, ?)",
            (post_id, job.target_id, next_no, thread["author_id"], bundle.body, job.id, now),
        )
        self._record_body_references(conn, post_id, job.target_id, bundle.body, strict=True)
        persona = bundle.persona.strip()[:400]
        self._remember_cast(
            conn, job.target_id, str(thread["author_id"]), now, memory=persona or None
        )
        conn.execute(
            "UPDATE threads SET last_activity_at = ?, initial_generated = 1, "
            "op_persona = CASE WHEN ? != '' THEN ? ELSE op_persona END WHERE id = ?",
            (now, persona, persona, job.target_id),
        )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)

    # ------------------------------------------------------------ weekly report

    def request_weekly_report(
        self, board_id: str | None = None, *, days: int = 7, now: str | None = None
    ) -> str:
        """Queue one manual digest of the last ``days`` days. Never automatic."""
        days = max(1, min(31, int(days)))
        end = now or now_iso()
        start = _at(parse_iso(end) - timedelta(days=days))
        digest = self.weekly_digest(start, end, board_id=board_id)
        if not digest["threads"]:
            raise ServiceError("最近这段时间没有可以汇总的发言。先聊点什么再来生成周报吧。")
        target_id = board_id or "global"
        payload = {
            "period_start": start,
            "period_end": end,
            "board_id": board_id,
            "days": days,
            "stats": digest["stats"],
        }
        with self.db.write() as conn:
            if board_id is not None:
                board = conn.execute(
                    "SELECT id FROM boards WHERE id = ? AND archived_at IS NULL", (board_id,)
                ).fetchone()
                if board is None:
                    raise ServiceError("找不到这个版块。")
            active = conn.execute(
                "SELECT id FROM jobs WHERE kind = 'weekly_report' AND target_kind = 'report' "
                "AND target_id = ? AND status IN ('queued', 'running') ORDER BY created_at LIMIT 1",
                (target_id,),
            ).fetchone()
            if active is not None:
                return str(active["id"])
            return self._add_job(conn, "weekly_report", "report", target_id, payload)

    def weekly_digest(
        self, period_start: str, period_end: str, *, board_id: str | None = None
    ) -> dict[str, Any]:
        """Collect bounded statistics + a compact digest for the report prompt.

        This is the "compression" input: the model never sees every raw post;
        it sees counts plus selected excerpts with thread codes.
        """
        with self.db.read() as conn:
            board_clause = " AND t.board_id = ?" if board_id else ""
            params: tuple[Any, ...] = (period_start, period_end) + ((board_id,) if board_id else ())

            def count(sql: str, extra: tuple[Any, ...] = ()) -> int:
                return int(conn.execute(sql, extra).fetchone()["n"])

            active_threads = count(
                "SELECT COUNT(DISTINCT t.id) AS n FROM threads t JOIN boards b ON b.id = t.board_id "
                "JOIN posts p ON p.thread_id = t.id "
                "WHERE t.deleted_at IS NULL AND b.archived_at IS NULL AND p.deleted_at IS NULL "
                "AND p.created_at >= ? AND p.created_at <= ?" + board_clause,
                params,
            )
            new_threads = count(
                "SELECT COUNT(*) AS n FROM threads t JOIN boards b ON b.id = t.board_id "
                "WHERE t.deleted_at IS NULL AND b.archived_at IS NULL "
                "AND t.created_at >= ? AND t.created_at <= ?" + board_clause,
                params,
            )
            posts_count = count(
                "SELECT COUNT(*) AS n FROM posts p JOIN threads t ON t.id = p.thread_id "
                "JOIN boards b ON b.id = t.board_id WHERE p.deleted_at IS NULL "
                "AND t.deleted_at IS NULL AND b.archived_at IS NULL "
                "AND p.created_at >= ? AND p.created_at <= ?" + board_clause,
                params,
            )
            resident_count = count(
                "SELECT COUNT(DISTINCT p.author_id) AS n FROM posts p JOIN identities i ON i.id = p.author_id "
                "JOIN threads t ON t.id = p.thread_id JOIN boards b ON b.id = t.board_id "
                "WHERE p.deleted_at IS NULL AND t.deleted_at IS NULL AND b.archived_at IS NULL "
                "AND i.kind = 'resident' AND p.created_at >= ? AND p.created_at <= ?" + board_clause,
                params,
            )
            top_boards = conn.execute(
                "SELECT b.name AS name, COUNT(*) AS n FROM posts p JOIN threads t ON t.id = p.thread_id "
                "JOIN boards b ON b.id = t.board_id WHERE p.deleted_at IS NULL "
                "AND t.deleted_at IS NULL AND b.archived_at IS NULL "
                "AND p.created_at >= ? AND p.created_at <= ?" + board_clause
                + " GROUP BY b.id ORDER BY n DESC, b.name LIMIT 5",
                params,
            ).fetchall()
            thread_rows = conn.execute(
                "SELECT t.*, b.name AS board_name, "
                "(SELECT COUNT(*) FROM posts p WHERE p.thread_id = t.id AND p.deleted_at IS NULL "
                "AND p.created_at >= ? AND p.created_at <= ?) AS period_posts "
                "FROM threads t JOIN boards b ON b.id = t.board_id "
                "WHERE t.deleted_at IS NULL AND b.archived_at IS NULL AND t.code IS NOT NULL "
                "AND EXISTS(SELECT 1 FROM posts p WHERE p.thread_id = t.id AND p.deleted_at IS NULL "
                "AND p.created_at >= ? AND p.created_at <= ?) "
                + ("AND t.board_id = ? " if board_id else "")
                + "ORDER BY period_posts DESC, t.last_activity_at DESC LIMIT 12",
                (period_start, period_end, period_start, period_end) + ((board_id,) if board_id else ()),
            ).fetchall()
            digest_lines: list[str] = []
            used_codes: list[str] = []
            for row in thread_rows:
                used_codes.append(str(row["code"]))
                posts = conn.execute(
                    "SELECT p.*, i.code AS author_code, i.kind AS author_kind FROM posts p "
                    "JOIN identities i ON i.id = p.author_id WHERE p.thread_id = ? AND p.deleted_at IS NULL "
                    "ORDER BY p.no",
                    (row["id"],),
                ).fetchall()
                op = next((p for p in posts if int(p["no"]) == 1), None)
                in_period = [p for p in posts if period_start <= p["created_at"] <= period_end]
                selected: list[Any] = []
                if op is not None:
                    selected.append(op)
                for post in in_period[-2:]:
                    if post is not op and all(post["id"] != old["id"] for old in selected):
                        selected.append(post)
                lines = [
                    f"串号 {row['code']} ｜ [{row['board_name']}] {row['title']} ｜ "
                    f"本期 {int(row['period_posts'])} 条发言，共 {len(posts)} 楼"
                ]
                for post in selected[:3]:
                    who = "我" if post["author_kind"] == "owner" else post["author_code"]
                    lines.append(f"  No.{post['no']} {who}：{_clip(str(post['body']), 260)}")
                digest_lines.append("\n".join(lines))
        stats = {
            "active_threads": active_threads,
            "new_threads": new_threads,
            "posts": posts_count,
            "residents_posting": resident_count,
            "top_boards": [{"name": row["name"], "posts": int(row["n"])} for row in top_boards],
        }
        summary = (
            f"时间窗：{period_start} ～ {period_end}\n"
            f"发言总数 {posts_count}；有发言的串 {active_threads}（其中新串 {new_threads}）；"
            f"参与发言的常驻岛民 {resident_count} 位。\n"
            f"最活跃的版块："
            + ("、".join(f"{item['name']}({item['posts']})" for item in stats["top_boards"]) or "（无）")
            + "\n\n【精选串摘录（只可以使用这些串号引用）】\n"
            + ("\n\n".join(digest_lines) if digest_lines else "（没有可用的摘录）")
        )
        return {
            "stats": stats,
            "text": summary,
            "threads": [str(row["code"]) for row in thread_rows],
            "thread_codes": used_codes,
        }

    def list_reports(self, board_id: str | None = None, limit: int = 50) -> list[Report]:
        with self.db.read() as conn:
            if board_id is None:
                rows = conn.execute(
                    "SELECT * FROM reports ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reports WHERE scope_board_id IS NULL OR scope_board_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (board_id, limit),
                ).fetchall()
        return [_report(row) for row in rows]

    def get_report(self, report_id: str) -> Report:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            raise ServiceError("找不到这份周报。")
        return _report(row)

    def _apply_weekly_report(
        self,
        conn: sqlite3.Connection,
        job: Job,
        bundle: WeeklyReportBundle,
        usage: dict[str, Any] | None,
        model: str | None,
        prompt_version: str | None,
    ) -> None:
        try:
            payload = json.loads(job.payload_json or "{}")
        except ValueError:
            payload = {}
        period_start = payload.get("period_start") or _in_seconds(-7 * 86400)
        period_end = payload.get("period_end") or now_iso()
        board_id = payload.get("board_id")
        scope_name = "全岛"
        if board_id:
            board = conn.execute("SELECT name FROM boards WHERE id = ?", (board_id,)).fetchone()
            if board is None:
                raise BundleError("这份周报对应的版块不存在。")
            scope_name = board["name"]
        existing_codes = {
            str(row["code"])
            for row in conn.execute("SELECT code FROM threads WHERE deleted_at IS NULL AND code IS NOT NULL")
        }
        for code in bundle.thread_codes:
            if code not in existing_codes:
                raise BundleError(f"周报的 thread_codes 引用了不存在的串号：{code}")
        if not bundle.thread_codes:
            raise BundleError("周报至少要引用一个具体串：thread_codes 不能为空，正文请用 >>串号 或 >>串号/No.N。")
        for code in bundle.thread_codes:
            if not re.search(rf">>{re.escape(code)}(?:/No\.\d+)?", bundle.body):
                raise BundleError(f"thread_codes 里的 {code} 没有在周报正文中被引用。")
        for match in re.finditer(r">>([A-Z0-9]{8})(?:/No\.\d+)?", bundle.body):
            if match.group(1) not in existing_codes:
                raise BundleError(f"周报正文引用了不存在的串号（周报正文不能引用周报）：{match.group(1)}")
        report_code = self._allocate_report_code(conn)
        conn.execute(
            "INSERT INTO reports (id, title, body, period_start, period_end, scope_board_id, scope_name, "
            "stats_json, created_at, job_id, code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_id("rep"),
                bundle.title.strip()[:80],
                bundle.body.strip()[:8000],
                period_start,
                period_end,
                board_id,
                scope_name,
                json.dumps(payload.get("stats") or {}, ensure_ascii=False),
                now_iso(),
                job.id,
                report_code,
            ),
        )
        self._mark_job_done(conn, job.id, usage, model, prompt_version)
