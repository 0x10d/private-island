from __future__ import annotations

import random
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from conftest import SmartFakeLLM, replies_bundle, stub_bundle
from island import activity, rss
from island.config import Settings
from island.contract import BoardPromptBundle, parse_bundle
from island.db import Database
from island.generation import GenerationRunner, drain_jobs
from island.service import IslandService
from island.util import now_iso, parse_iso


@pytest.fixture()
def service(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    return IslandService(db)


def _after(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _rss_xml(count: int) -> bytes:
    items = []
    for i in range(1, count + 1):
        items.append(
            f"""
            <item>
              <title>测试新闻第 {i} 条</title>
              <link>https://example.test/news/{i}</link>
              <guid>guid-{i}</guid>
              <pubDate>Mon, 22 Dec 2026 10:0{i % 10}:00 GMT</pubDate>
              <description><![CDATA[<p>这是第 {i} 条新闻的正文。</p><script>alert("x")</script>]]></description>
            </item>
            """
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        "<title>测试日报</title><link>https://example.test/</link>"
        "<description>一个测试订阅源</description>"
        + "".join(items)
        + "</channel></rss>"
    ).encode("utf-8")


def test_activity_tick_creates_prompts_stubs_and_warms_drafts(service):
    settings = Settings(
        auto_reply_enabled=False,
        auto_stub_enabled=True,
        stub_target=2,
        stub_fill_interval_minutes=60,
        warm_stub_enabled=False,
        auto_reply_avg_minutes=5,
    )
    result = activity.scheduler_tick(service, settings, rng=random.Random(1), ai_ready=True)
    assert len(result.prompts) == 12
    assert len(result.stubs) == 11  # all boards except the news board
    assert result.warmed == []
    assert result.feeds == []

    fake = SmartFakeLLM()
    assert drain_jobs(service, fake) == len(result.prompts) + len(result.stubs)
    boards = service.list_boards()
    assert all(board.system_prompt for board in boards)
    assert all(board.prompt_source == "ai" for board in boards)
    assert all(board.stub_count == 2 for board in boards if board.kind != "news")
    assert next(board for board in boards if board.kind == "news").stub_count == 0
    # A second tick inside the cooldown does not generate more prompts/drafts.
    again = activity.scheduler_tick(service, settings, rng=random.Random(2), ai_ready=True)
    assert again.prompts == [] and again.stubs == []

    # Every draft is an AI-generated shell: no posts until it is opened/warmed.
    stubs = [thread for board in boards for thread in service.list_threads(board.id) if thread.is_stub]
    assert len(stubs) == 22
    assert all(thread.post_count == 0 and thread.author_id is None for thread in stubs)

    warmed = service.warm_some_stubs(probability=1.0, rng=random.Random(3))
    assert len(warmed) == 22
    assert drain_jobs(service, SmartFakeLLM()) == 22
    published_ai = [
        thread
        for board in service.list_boards()
        for thread in service.list_threads(board.id)
        if thread.origin == "ai" and not thread.is_stub
    ]
    assert len(published_ai) == 22
    for thread in published_ai:
        posts = service.list_posts(thread.id)
        assert [post.no for post in posts] == [1, 2, 3]
        assert posts[0].author_kind == "ephemeral"
        assert re.fullmatch(r"[a-z]{6}", posts[0].author_code)
        assert any(post.author_kind == "ephemeral" for post in posts[1:])
    assert all(service.get_board(board.id).stub_count == 0 for board in service.list_boards())
    # Warmth is rolled only once per draft.
    assert service.warm_some_stubs(probability=1.0, rng=random.Random(4)) == []


def test_warm_some_stubs_random_subset_and_news_is_excluded(service):
    board = service.get_board("brd_creation")
    service.enqueue_stub_ideas(board.id, 2)
    drain_jobs(service, SmartFakeLLM())
    stubs = [t for t in service.list_threads(board.id) if t.is_stub]
    assert len(stubs) == 2

    class SeqRng:
        def __init__(self, values):
            self.values = list(values)

        def random(self):
            return self.values.pop(0)

    # One of the two drafts is chosen; the other is marked decided but stays a stub.
    warmed = service.warm_some_stubs(probability=0.5, rng=SeqRng([0.1, 0.9]))
    assert len(warmed) == 1
    drain_jobs(service, SmartFakeLLM())
    threads = service.list_threads(board.id)
    assert sum(1 for t in threads if t.stage == "published") == 1
    assert sum(1 for t in threads if t.is_stub) == 1
    assert service.warm_some_stubs(probability=1.0) == []


def test_board_prompt_contract_and_inclusion_in_system_message(service):
    board = service.get_board("brd_creation")
    job_id = service.request_board_prompt(board.id)
    job = service.claim_next_job()
    assert job is not None and job.kind == "board_prompt"
    fake = SmartFakeLLM()
    assert GenerationRunner(service, fake).run(job) is True
    board = service.get_board(board.id)
    assert service.get_job(job_id).status == "done"
    assert board.system_prompt and board.prompt_source == "ai"
    assert "认真又松弛" in board.system_prompt
    # Non-forced request does nothing once the prompt exists.
    assert service.request_board_prompt(board.id) is None

    manual = "这是我自己写的独特版块暗号：只聊具体作品和创作卡点，不要空话。"
    service.update_board(board.id, name=board.name, brief=board.brief, system_prompt=manual)
    board = service.get_board(board.id)
    assert board.system_prompt == manual and board.prompt_source == "manual"

    thread_id = service.create_thread(board.id, "一个创作问题", "我卡在这里了。")
    service.ensure_open(thread_id)
    claimed = service.claim_next_job()
    fake2 = SmartFakeLLM()
    assert GenerationRunner(service, fake2).run(claimed) is True
    assert "独特版块暗号" in fake2.calls[0][0]["content"]

    # Changing name/brief invalidates an AI-written prompt for auto-regeneration
    # but leaves a hand-written prompt alone.
    service.update_board(board.id, name=board.name, brief="新的简介", system_prompt=board.system_prompt)
    assert service.get_board(board.id).system_prompt == manual
    service.request_board_prompt(board.id, force=True)
    forced = service.claim_next_job()
    assert GenerationRunner(service, SmartFakeLLM()).run(forced) is True
    board = service.get_board(board.id)
    assert board.prompt_source == "ai"
    service.update_board(board.id, name=board.name, brief="又一个新的简介", system_prompt=board.system_prompt)
    after = service.get_board(board.id)
    assert after.system_prompt == "" and after.prompt_source == ""
    assert service.request_board_prompt(board.id) is not None

    with pytest.raises(Exception):
        parse_bundle({"schema": "island.content/v1", "kind": "board_prompt", "board": "creation", "system_prompt": "太短"})
    assert isinstance(
        parse_bundle(
            {
                "schema": "island.content/v1",
                "kind": "board_prompt",
                "board": "creation",
                "system_prompt": "这是一段足够长的版块系统提示词，用来说明这个版块应该聊什么以及岛民的语气。",
            }
        ),
        BoardPromptBundle,
    )


def test_delayed_replies_extend_merge_and_manual_advance(service):
    thread_id = service.create_thread("brd_general", "定时回复测试", "正文")
    job_id = service.ensure_open(thread_id, initial_delay_seconds=300)
    assert job_id is not None
    job = service.get_job(job_id)
    assert job is not None and job.run_after is not None
    assert parse_iso(job.run_after) > datetime.now(timezone.utc)
    assert service.claim_next_job(now=_after(120)) is None
    assert service.claim_next_job(now=_after(301)) is not None  # now the initial job is due

    # A fresh thread with auto-generation off queues nothing until manual summon.
    second = service.create_thread("brd_general", "关掉自动回复", "正文")
    assert service.ensure_open(second, initial_delay_seconds=None) is None
    assert service.claim_next_job() is None
    service.add_owner_reply(second, "自己补一句。", auto_generate=False)
    assert service.claim_next_job() is None

    # A reply-triggered auto job is scheduled in the future.
    service.add_owner_reply(second, "再来一句，等岛民接话。", auto_generate=True, delay_seconds=260)
    assert service.claim_next_job(now=_after(120)) is None
    due_job = service.get_job(service.jobs_for_target(second)[0].id)
    assert due_job is not None and due_job.kind == "after_my_reply"
    # Another post extends the waiting batch rather than making a second one.
    service.add_owner_reply(second, "再补充。", auto_generate=True, delay_seconds=400)
    waiting = [j for j in service.jobs_for_target(second) if j.status == "queued"]
    assert len(waiting) == 1
    assert parse_iso(waiting[0].run_after) >= parse_iso(now_iso()) + timedelta(seconds=395)
    # Manual summon pulls an already-waiting batch forward to now.
    assert service.request_manual_summon(second) == waiting[0].id
    pulled = service.get_job(waiting[0].id)
    assert pulled is not None and parse_iso(pulled.run_after) <= datetime.now(timezone.utc)
    claimed = service.claim_next_job()
    assert claimed is not None and claimed.id == waiting[0].id
    assert GenerationRunner(service, SmartFakeLLM()).run(claimed) is True
    # Any successful growth batch counts as "initial generation done".
    assert service.get_thread(second).initial_generated == 1
    assert service.ensure_open(second, initial_delay_seconds=0) is None
    assert len(service.list_posts(second)) == 6  # OP + 3 own replies + 1 manual batch of 2


def test_inflight_auto_prompt_never_overwrites_manual_prompt(service):
    board = service.get_board("brd_music")
    first = service.request_board_prompt(board.id)
    job = service.claim_next_job()
    assert first is not None and job is not None and job.kind == "board_prompt"
    manual = "我手写的版块提示词：只聊具体的专辑、现场和听歌时的瞬间，不要乐评八股。"
    service.update_board(board.id, name=board.name, brief=board.brief, system_prompt=manual)
    assert GenerationRunner(service, SmartFakeLLM()).run(job) is True
    saved = service.get_board(board.id)
    assert saved.system_prompt == manual and saved.prompt_source == "manual"
    # An explicit "AI rewrite" may replace a manual prompt.
    forced = service.request_board_prompt(board.id, force=True)
    forced_job = service.claim_next_job()
    assert forced is not None and forced_job is not None
    assert GenerationRunner(service, SmartFakeLLM()).run(forced_job) is True
    assert service.get_board(board.id).prompt_source == "ai"


def test_rss_ingests_disguised_threads_dedupes_and_generates_comments(service):
    news = next(board for board in service.list_boards() if board.kind == "news")
    feed = service.add_feed(news.id, "https://example.test/feed.xml")
    first = rss.ingest_feed(service, feed.id, fetch=lambda url: _rss_xml(8))
    assert first == 3
    threads = service.list_threads(news.id)
    assert len(threads) == 3
    assert all(t.origin == "rss" and t.stage == "published" for t in threads)
    assert all(t.author_code and re.fullmatch(r"[a-z]{6}", t.author_code) for t in threads)
    assert all(t.author_kind == "ephemeral" for t in threads)
    titles = {t.title for t in threads}
    assert "测试新闻第 1 条" in titles
    posts = service.list_posts(threads[0].id)
    assert len(posts) == 1
    assert posts[0].origin == "rss"
    assert "第 1 条新闻的正文" in posts[0].body or "正文" in posts[0].body
    assert "<p>" not in posts[0].body and "alert(" not in posts[0].body
    assert "https://example.test/news/" in posts[0].body
    feed_after = service.get_feed(feed.id)
    assert feed_after.title == "测试日报"
    assert feed_after.last_success_at is not None and feed_after.last_error is None
    assert feed_after.item_count == 3

    # Polling the same XML again is deduplicated by guid.
    assert rss.ingest_feed(service, feed.id, fetch=lambda url: _rss_xml(8)) == 5
    assert len(service.list_threads(news.id)) == 8
    assert rss.ingest_feed(service, feed.id, fetch=lambda url: _rss_xml(8)) == 0

    # Opening a news thread immediately queues its first AI comments; OP stays RSS.
    rss_thread = next(t for t in service.list_threads(news.id) if t.origin == "rss")
    assert service.ensure_open(rss_thread.id, initial_delay_seconds=0) is not None
    job = service.claim_next_job()
    fake = SmartFakeLLM()
    assert GenerationRunner(service, fake).run(job) is True
    assert fake.calls and "测试新闻" in fake.calls[0][1]["content"]
    all_posts = service.list_posts(rss_thread.id)
    assert len(all_posts) == 3
    assert all_posts[0].origin == "rss"
    assert all(p.author_kind == "ephemeral" for p in all_posts[1:])
    assert service.get_thread(rss_thread.id).origin == "rss"

    # Second feed via the job queue: an RSS fetch works without an AI key.
    feed2 = service.add_feed(news.id, "https://example.test/feed2.xml")
    job_id = rss.enqueue_feed_now(service, feed2.id)
    fetch_job = service.claim_next_job()
    assert fetch_job is not None and fetch_job.kind == "rss_fetch" and fetch_job.id == job_id
    assert rss.run_feed_fetch_job(service, fetch_job, fetch=lambda url: _rss_xml(3)) is True
    assert service.get_job(job_id).status == "done"
    assert service.get_feed(feed2.id).item_count == 3

    # The scheduler queues due RSS polling even when ai_ready is False.
    settings = Settings(
        auto_stub_enabled=False,
        warm_stub_enabled=False,
        auto_reply_enabled=False,
        rss_poll_minutes=5,
    )
    feed3 = service.add_feed(news.id, "https://example.test/feed3.xml")
    result = activity.scheduler_tick(service, settings, rng=random.Random(1), ai_ready=False)
    assert result.prompts == [] and result.stubs == [] and result.warmed == []
    assert len(result.feeds) == 1

    # only news board accepts feeds
    with pytest.raises(Exception):
        service.add_feed("brd_general", "https://example.test/other.xml")


def test_me_history_and_stats(service):
    thread_id = service.create_thread("brd_general", "我的第一篇记录", "今天想到的事。")
    service.add_owner_reply(thread_id, "后来我又补充了一句。")
    service.record_visit(thread_id)
    service.record_visit(thread_id)
    stats = service.my_stats()
    assert stats == {"threads": 1, "replies": 1, "residents": 0, "visited": 1}
    mine = service.list_my_threads()
    assert len(mine) == 1 and mine[0].id == thread_id
    replies = service.list_my_replies()
    assert len(replies) == 1 and replies[0].body == "后来我又补充了一句。"
    assert replies[0].no == 2 and replies[0].thread_title == "我的第一篇记录"
    visits = service.get_visit_history()
    assert len(visits) == 1 and visits[0].view_count == 2
    assert visits[0].reply_count == 1
    owner = service.get_identity("idm_owner")
    assert owner.code == "我" and owner.kind == "owner"


def test_v1_database_migrates_without_losing_existing_data(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE boards (id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            brief TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'normal',
            settings_json TEXT NOT NULL DEFAULT '{}', position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, archived_at TEXT);
        CREATE TABLE identities (id TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
            retired_at TEXT, origin_post_id TEXT);
        CREATE TABLE resident_profiles (identity_id TEXT PRIMARY KEY, bio TEXT NOT NULL DEFAULT '',
            traits_json TEXT NOT NULL DEFAULT '[]', voice TEXT NOT NULL DEFAULT '',
            interests_json TEXT NOT NULL DEFAULT '[]', memory_md TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL);
        CREATE TABLE threads (id TEXT PRIMARY KEY, board_id TEXT NOT NULL, title TEXT NOT NULL,
            hook TEXT NOT NULL DEFAULT '', author_id TEXT, origin TEXT NOT NULL, stage TEXT NOT NULL,
            initial_generated INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
            opened_at TEXT, last_activity_at TEXT NOT NULL);
        CREATE TABLE posts (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, no INTEGER NOT NULL,
            author_id TEXT NOT NULL, body TEXT NOT NULL, reply_to_no INTEGER, stance TEXT, reason TEXT,
            origin TEXT NOT NULL, job_id TEXT, created_at TEXT NOT NULL, UNIQUE (thread_id, no));
        CREATE TABLE quotes (post_id TEXT NOT NULL, quoted_thread_id TEXT NOT NULL,
            quoted_no INTEGER NOT NULL, PRIMARY KEY (post_id, quoted_thread_id, quoted_no));
        CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, target_kind TEXT NOT NULL,
            target_id TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT, model TEXT, prompt_version TEXT, usage_json TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
            started_at TEXT, finished_at TEXT);
        """
    )
    now = now_iso()
    con.execute("INSERT INTO identities VALUES ('idm_owner','我','owner','active',?,NULL,NULL)", (now,))
    con.execute(
        "INSERT INTO boards (id, slug, name, brief, kind, position, created_at) "
        "VALUES ('brd_general','general','综合','旧简介','normal',1,?)",
        (now,),
    )
    con.execute(
        "INSERT INTO threads (id, board_id, title, author_id, origin, stage, initial_generated, created_at, last_activity_at) "
        "VALUES ('th_old','brd_general','旧串','idm_owner','owner','published',1,?,?)",
        (now, now),
    )
    con.execute(
        "INSERT INTO posts (id, thread_id, no, author_id, body, origin, created_at) "
        "VALUES ('pst_old','th_old',1,'idm_owner','旧正文','owner',?)",
        (now,),
    )
    con.execute(
        "INSERT INTO jobs (id, kind, target_kind, target_id, status, created_at) "
        "VALUES ('job_old','initial_replies','thread','th_old','done',?)",
        (now,),
    )
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()

    db = Database(path)
    db.initialize()
    db.initialize()
    service = IslandService(db)
    boards = service.list_boards()
    assert len(boards) == 12
    assert next(b for b in boards if b.slug == "news").kind == "news"
    assert next(b for b in boards if b.slug == "general").brief == "旧简介"
    assert service.get_thread("th_old").title == "旧串"
    assert service.list_posts("th_old")[0].body == "旧正文"
    with sqlite3.connect(path) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 4
        cols = {row[1] for row in check.execute("PRAGMA table_info(threads)")}
        assert {"warm_decided", "source_json"} <= cols
        job_cols = {row[1] for row in check.execute("PRAGMA table_info(jobs)")}
        assert "run_after" in job_cols
        assert check.execute("SELECT COUNT(*) FROM thread_visits").fetchone()[0] == 0
        assert check.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 0
        styles = service.list_styles()
        assert len(styles) >= 4 and sum(1 for style in styles if style.is_default) == 1
        assert service.get_thread("th_old").code and len(service.get_thread("th_old").code) == 8
        assert "op_persona" in cols and "code" in cols
        # An old due-neutral done job is untouched; a queued one gets NULL run_after and is due.
        assert check.execute("SELECT run_after FROM jobs WHERE id='job_old'").fetchone()[0] is None
