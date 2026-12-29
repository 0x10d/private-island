from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .util import new_report_code, new_thread_code, now_iso


SCHEMA = """
CREATE TABLE IF NOT EXISTS boards (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    brief TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'normal',
    settings_json TEXT NOT NULL DEFAULT '{}',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    archived_at TEXT,
    system_prompt TEXT NOT NULL DEFAULT '',
    prompt_source TEXT NOT NULL DEFAULT '',
    prompt_updated_at TEXT,
    last_auto_stub_at TEXT
);

CREATE TABLE IF NOT EXISTS identities (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind TEXT NOT NULL CHECK (kind IN ('owner', 'ephemeral', 'resident')),
    state TEXT NOT NULL CHECK (state IN ('active', 'retired')),
    created_at TEXT NOT NULL,
    retired_at TEXT,
    origin_post_id TEXT
);

CREATE TABLE IF NOT EXISTS resident_profiles (
    identity_id TEXT PRIMARY KEY REFERENCES identities(id) ON DELETE CASCADE,
    bio TEXT NOT NULL DEFAULT '',
    traits_json TEXT NOT NULL DEFAULT '[]',
    voice TEXT NOT NULL DEFAULT '',
    interests_json TEXT NOT NULL DEFAULT '[]',
    memory_md TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    board_id TEXT NOT NULL REFERENCES boards(id),
    title TEXT NOT NULL,
    hook TEXT NOT NULL DEFAULT '',
    author_id TEXT REFERENCES identities(id),
    origin TEXT NOT NULL CHECK (origin IN ('owner', 'ai', 'rss')),
    stage TEXT NOT NULL CHECK (stage IN ('stub', 'published')),
    initial_generated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    opened_at TEXT,
    last_activity_at TEXT NOT NULL,
    warm_decided INTEGER NOT NULL DEFAULT 0,
    source_json TEXT,
    deleted_at TEXT,
    style_id TEXT NOT NULL DEFAULT '',
    style_prompt TEXT NOT NULL DEFAULT '',
    code TEXT,
    op_persona TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_threads_board ON threads(board_id, last_activity_at DESC);

CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(id),
    no INTEGER NOT NULL,
    author_id TEXT NOT NULL REFERENCES identities(id),
    body TEXT NOT NULL,
    reply_to_no INTEGER,
    stance TEXT,
    reason TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('owner', 'ai', 'rss')),
    job_id TEXT,
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    edited_at TEXT,
    UNIQUE (thread_id, no)
);

CREATE INDEX IF NOT EXISTS idx_posts_thread ON posts(thread_id, no);
CREATE INDEX IF NOT EXISTS idx_posts_author ON posts(author_id);

CREATE TABLE IF NOT EXISTS quotes (
    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    quoted_thread_id TEXT NOT NULL,
    quoted_no INTEGER NOT NULL,
    PRIMARY KEY (post_id, quoted_thread_id, quoted_no)
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    model TEXT,
    prompt_version TEXT,
    usage_json TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    run_after TEXT,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_target ON jobs(target_kind, target_id);

CREATE TABLE IF NOT EXISTS thread_visits (
    thread_id TEXT PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE,
    last_viewed_at TEXT NOT NULL,
    view_count INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS feeds (
    id TEXT PRIMARY KEY,
    board_id TEXT NOT NULL REFERENCES boards(id),
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    site_url TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_items (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    guid TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    thread_id TEXT NOT NULL REFERENCES threads(id),
    created_at TEXT NOT NULL,
    UNIQUE (feed_id, guid)
);

CREATE INDEX IF NOT EXISTS idx_feed_items_feed ON feed_items(feed_id);

CREATE TABLE IF NOT EXISTS style_presets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    instructions TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_post ON attachments(post_id);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    scope_board_id TEXT,
    scope_name TEXT NOT NULL DEFAULT '',
    stats_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    job_id TEXT,
    code TEXT
);

CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at DESC);

CREATE TABLE IF NOT EXISTS thread_cast (
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    identity_id TEXT NOT NULL REFERENCES identities(id) ON DELETE CASCADE,
    memory TEXT NOT NULL DEFAULT '',
    first_spoke_at TEXT NOT NULL,
    last_spoke_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, identity_id)
);

CREATE INDEX IF NOT EXISTS idx_thread_cast_identity ON thread_cast(identity_id);

CREATE TABLE IF NOT EXISTS thread_pending_replies (
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    identity_id TEXT NOT NULL REFERENCES identities(id) ON DELETE CASCADE,
    target_no INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, identity_id)
);

CREATE INDEX IF NOT EXISTS idx_thread_pending_thread ON thread_pending_replies(thread_id);

CREATE TABLE IF NOT EXISTS report_citations (
    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    PRIMARY KEY (post_id, report_id)
);

CREATE INDEX IF NOT EXISTS idx_report_citations_report ON report_citations(report_id);
"""


DEFAULT_BOARDS: list[tuple[str, str, str, str]] = [
    ("general", "综合", "日常杂谈，什么都能聊。记录突然冒出来的念头、问题和见闻。", "normal"),
    ("news", "新闻", "新闻、时事与订阅推送。把值得关注的事件带到这里，看看岛民们怎么说。", "news"),
    ("creation", "创作", "写作、绘画、音乐、做东西……记录创作中的问题、卡点、灵感与方法。", "normal"),
    ("literature", "文学", "小说、诗、散文、写作与阅读。可以为一段文字停下来。", "normal"),
    ("linguistics", "语言学", "语言、文字、语法、词源、方言与翻译。对说话这件事本身好奇。", "normal"),
    ("music", "音乐", "听歌、乐评、乐理、乐器与声音。分享正在循环的那一首。", "normal"),
    ("acg", "二次元", "动画、漫画与同人。新番、旧作、角色和那些让人念念不忘的分镜。", "normal"),
    ("games", "游戏", "电子游戏、桌游、独立游戏与游戏设计。难度、机制、叙事和手感。", "normal"),
    ("screen", "影视", "电影、剧集、纪录片与影像。镜头、剧作和看完之后的余味。", "normal"),
    ("science", "科学", "数学、物理、生物、心理与一切好奇。允许外行提问。", "normal"),
    ("technology", "技术", "编程、软件、数码、AI 与工具。好用、难用，以及为什么。", "normal"),
    ("history", "历史", "历史、考古、人类学与旧日之事。细节比结论更有意思。", "normal"),
]


SCHEMA_VERSION = 5

COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "boards": [
        ("system_prompt", "TEXT NOT NULL DEFAULT ''"),
        ("prompt_source", "TEXT NOT NULL DEFAULT ''"),
        ("prompt_updated_at", "TEXT"),
        ("last_auto_stub_at", "TEXT"),
    ],
    "threads": [
        ("warm_decided", "INTEGER NOT NULL DEFAULT 0"),
        ("source_json", "TEXT"),
        ("deleted_at", "TEXT"),
        ("style_id", "TEXT NOT NULL DEFAULT ''"),
        ("style_prompt", "TEXT NOT NULL DEFAULT ''"),
        ("code", "TEXT"),
        ("op_persona", "TEXT NOT NULL DEFAULT ''"),
    ],
    "jobs": [("run_after", "TEXT")],
    "posts": [("deleted_at", "TEXT"), ("edited_at", "TEXT")],
    "reports": [("code", "TEXT")],
}


BUILTIN_STYLES: list[tuple[str, str, str, int]] = [
    (
        "sty_natural",
        "自然论坛（默认）",
        "像真实的匿名论坛网友一样说人话：短句、口语、具体，通常一到三句就够。可以直接接别人的话，"
        "不必每条都写成完整小作文，也不用每句都主谓宾齐全。禁止『值得注意的是』『不难发现』"
        "『在这个……的时代』『不是……而是……』『或许，这就是……』这类套话；不要排比、不要硬造金句、"
        "不要总结陈词或升华；少用破折号、比喻和四字成语。不要客服式礼貌，不要每条都赞同，不要列一二三点。",
        1,
    ),
    (
        "sty_terse",
        "短句省流",
        "更短、更省。每条尽量不超过 40 字，一到两句，能一句说完就一句。少用形容词和修饰语，不写比喻，"
        "不排比，不先设问再自答。像随手敲出来的回复，可以有省略、不完整句和语气词，但意思要清楚。",
        0,
    ),
    (
        "sty_plain",
        "朴素白话",
        "朴素直白，就事论事。禁用网络烂梗和夸张比喻，不用『绝了』『太真实了』『狠狠……』这类感叹式套话；"
        "不表演文采，不喊口号。可以补充事实、个人经验或一个具体的反问，不要每段都总结观点。",
        0,
    ),
    (
        "sty_deadpan",
        "冷面克制",
        "冷面、克制，偶尔一句冷幽默，但不解释笑话。少用感叹号，不热情附和；可以先指出被忽略的前提，"
        "或轻轻挑刺。句子可以短促、留白，不写温暖的结尾和励志金句。",
        0,
    ),
]


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 8000")
        # Do not rely on the OS temp directory for sorts/indices: SQLite opens
        # TEMP directly and reports "unable to open database file" if that
        # directory is unavailable (seen with some venv/Windows launchers).
        conn.execute("PRAGMA temp_store = MEMORY")
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            for table, columns in COLUMN_MIGRATIONS.items():
                existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                for column, declaration in columns:
                    if column not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, run_after)")
            now = now_iso()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO identities (id, code, kind, state, created_at) "
                "VALUES ('idm_owner', '我', 'owner', 'active', ?)",
                (now,),
            )
            count = conn.execute("SELECT COUNT(*) AS n FROM boards").fetchone()["n"]
            if count == 0:
                for position, (slug, name, brief, kind) in enumerate(DEFAULT_BOARDS, start=1):
                    conn.execute(
                        "INSERT INTO boards (id, slug, name, brief, kind, position, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (f"brd_{slug}", slug, name, brief, kind, position, now),
                    )
            elif version < 2:
                # Existing islands from v0.1 gain the new preset boards. Never
                # overwrite or rename anything the owner already has.
                existing_slugs = {row["slug"] for row in conn.execute("SELECT slug FROM boards")}
                existing_names = {
                    row["name"].strip().lower() for row in conn.execute("SELECT name FROM boards")
                }
                position = int(
                    conn.execute("SELECT COALESCE(MAX(position), 0) AS p FROM boards").fetchone()["p"]
                )
                for slug, name, brief, kind in DEFAULT_BOARDS:
                    if slug in existing_slugs or name.strip().lower() in existing_names:
                        continue
                    position += 1
                    conn.execute(
                        "INSERT INTO boards (id, slug, name, brief, kind, position, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (f"brd_{slug}", slug, name, brief, kind, position, now),
                    )
            if version < 3:
                style_count = int(conn.execute("SELECT COUNT(*) AS n FROM style_presets").fetchone()["n"])
                if style_count == 0:
                    for style_id, name, instructions, is_default in BUILTIN_STYLES:
                        conn.execute(
                            "INSERT INTO style_presets (id, name, instructions, is_default, builtin, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 1, ?, ?)",
                            (style_id, name, instructions, is_default, now, now),
                        )
            # v0.4: every thread gets a short public code, including old data.
            missing_codes = conn.execute(
                "SELECT id FROM threads WHERE code IS NULL OR code = ''"
            ).fetchall()
            for row in missing_codes:
                while True:
                    code = new_thread_code()
                    clash = conn.execute("SELECT 1 FROM threads WHERE code = ?", (code,)).fetchone()
                    if clash is None:
                        break
                conn.execute("UPDATE threads SET code = ? WHERE id = ?", (code, row["id"]))
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_threads_code ON threads(code)")

            # v0.5: remember islanders per thread and backfill existing posters.
            conn.execute(
                "INSERT OR IGNORE INTO thread_cast "
                "(thread_id, identity_id, memory, first_spoke_at, last_spoke_at) "
                "SELECT p.thread_id, p.author_id, '', MIN(p.created_at), MAX(p.created_at) "
                "FROM posts p JOIN identities i ON i.id = p.author_id "
                "WHERE i.kind != 'owner' GROUP BY p.thread_id, p.author_id"
            )
            conn.execute(
                "UPDATE thread_cast SET memory = COALESCE(("
                "SELECT t.op_persona FROM threads t WHERE t.id = thread_cast.thread_id "
                "AND t.author_id = thread_cast.identity_id), '') "
                "WHERE memory = '' AND EXISTS ("
                "SELECT 1 FROM threads t WHERE t.id = thread_cast.thread_id "
                "AND t.author_id = thread_cast.identity_id AND t.op_persona != '')"
            )

            # v0.5: weekly reports get their own 8-char citation code (W + 7 chars).
            missing_report_codes = conn.execute(
                "SELECT id FROM reports WHERE code IS NULL OR code = ''"
            ).fetchall()
            for row in missing_report_codes:
                while True:
                    code = new_report_code()
                    clash_thread = conn.execute("SELECT 1 FROM threads WHERE code = ?", (code,)).fetchone()
                    clash_report = conn.execute("SELECT 1 FROM reports WHERE code = ?", (code,)).fetchone()
                    if clash_thread is None and clash_report is None:
                        break
                conn.execute("UPDATE reports SET code = ? WHERE id = ?", (code, row["id"]))
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_code ON reports(code)")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
