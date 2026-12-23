from __future__ import annotations

import sqlite3

import pytest

from conftest import SmartFakeLLM, open_bundle
from island.db import Database
from island.generation import GenerationRunner, drain_jobs
from island.service import IslandService, ServiceError


@pytest.fixture()
def service(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    return IslandService(db)


def test_edit_delete_posts_reply_target_and_soft_delete(service):
    thread_id = service.create_thread("brd_general", "原始标题", "一楼正文")
    before = service.get_thread(thread_id)
    assert before.op_body == "一楼正文"
    assert before.owner_involved is True
    assert before.style_id == "" and before.style_prompt == ""

    second_no = service.add_owner_reply(thread_id, "回复一楼", reply_to_no=1)
    assert second_no == 2
    posts = service.list_posts(thread_id)
    assert posts[1].reply_to_no == 1
    with pytest.raises(ServiceError):
        service.add_owner_reply(thread_id, "不存在的目标", reply_to_no=999)

    service.ensure_open(thread_id)
    drain_jobs(service, SmartFakeLLM())
    posts = service.list_posts(thread_id)
    assert len(posts) == 4
    ai_post = next(post for post in posts if post.author_kind != "owner")
    assert ai_post.no > 2
    saved_no = ai_post.no

    assert service.edit_post(ai_post.id, "我改过的 AI 发言") == thread_id
    edited = service.get_post(ai_post.id)
    assert edited.body == "我改过的 AI 发言" and edited.edited_at is not None
    with pytest.raises(ServiceError):
        service.edit_post(ai_post.id, "   ")

    assert service.delete_post(ai_post.id) == thread_id
    remaining = service.list_posts(thread_id)
    assert ai_post.id not in {post.id for post in remaining}
    assert [post.no for post in remaining] == [1, 2, 4]  # numbers are not renumbered
    with pytest.raises(ServiceError):
        service.edit_post(ai_post.id, "删除后不能再编辑")
    with pytest.raises(ServiceError):
        service.add_owner_reply(thread_id, "试图回复已删除楼", reply_to_no=saved_no)
    with pytest.raises(ServiceError):
        service.delete_post(remaining[0].id)  # OP cannot be deleted alone

    new_no = service.add_owner_reply(thread_id, "删除后的新回复")
    assert new_no == 5  # deleted floor numbers are never reused
    assert service.list_posts(thread_id)[-1].reply_to_no is None

    # A pending automatic job for a deleted thread is cancelled.
    doomed = service.create_thread("brd_general", "将被删的串", "正文")
    service.ensure_open(doomed, initial_delay_seconds=9999)
    pending_job = next(job for job in service.jobs_for_target(doomed) if job.status == "queued")
    service.delete_thread(doomed)
    assert service.get_job(pending_job.id).status == "cancelled"
    with pytest.raises(ServiceError):
        service.get_thread(doomed)
    assert doomed not in {thread.id for thread in service.list_threads("brd_general")}
    with pytest.raises(ServiceError):
        service.ensure_open(doomed)
    with pytest.raises(ServiceError):
        service.delete_thread(doomed)


def test_delete_board_hides_threads_and_removes_feeds(service):
    board = service.create_board("临时版", "用来测试删除")
    thread_id = service.create_thread(board.id, "将被隐藏的串", "正文")
    service.record_visit(thread_id)
    assert service.my_stats()["visited"] >= 1

    result = service.delete_board(board.id)
    assert result["threads"] == 1
    assert board.id not in {b.id for b in service.list_boards()}
    with pytest.raises(ServiceError):
        service.get_thread(thread_id)
    assert service.list_threads(board.id) == []
    assert service.get_visit_history() == []
    with sqlite3.connect(service.db.path) as check:
        hidden = check.execute(
            "SELECT deleted_at FROM threads WHERE id = ?", (thread_id,)
        ).fetchone()[0]
        archived = check.execute(
            "SELECT archived_at FROM boards WHERE id = ?", (board.id,)
        ).fetchone()[0]
        assert hidden is not None and archived is not None
    with pytest.raises(ServiceError):
        service.delete_board(board.id)

    feed = service.add_feed("brd_news", "https://example.test/delete-me.xml")
    assert feed.id
    service.delete_board("brd_news")
    assert service.list_feeds() == []


def test_merge_boards_defaults_keep_only_selected_threads(service):
    general = service.get_board("brd_general")
    literature = service.get_board("brd_literature")
    my_general = service.create_thread(general.id, "我的综合串", "正文")
    my_literature = service.create_thread(literature.id, "我的文学串", "正文")
    service.enqueue_stub_ideas(general.id, 1)
    drain_jobs(service, SmartFakeLLM())
    stubs = [thread for thread in service.list_threads(general.id) if thread.is_stub]
    assert stubs and all(not thread.owner_involved for thread in stubs)
    assert service.get_thread(my_general).owner_involved
    assert service.get_thread(my_literature).owner_involved

    keep = {my_general, my_literature}
    merged = service.merge_boards(
        general.id,
        literature.id,
        new_name="合并测试版",
        new_brief="两个版块合在一起",
        keep_thread_ids=keep,
    )
    assert merged.name == "合并测试版" and merged.kind == "normal"
    assert merged.system_prompt == "" and merged.prompt_source == ""
    active_ids = {board.id for board in service.list_boards()}
    assert merged.id in active_ids and general.id not in active_ids and literature.id not in active_ids
    kept_ids = {thread.id for thread in service.list_threads(merged.id)}
    assert kept_ids == keep
    assert merged.thread_count == 2
    for stub in stubs:
        with pytest.raises(ServiceError):
            service.get_thread(stub.id)
        with sqlite3.connect(service.db.path) as check:
            assert check.execute(
                "SELECT deleted_at FROM threads WHERE id = ?", (stub.id,)
            ).fetchone()[0] is not None
    assert {thread.id for thread in service.list_my_threads()} == keep
    assert {thread.board_id for thread in service.list_threads(merged.id)} == {merged.id}
    assert service.my_stats()["threads"] == 2

    # Unknown/extra ids are harmlessly ignored; the old boards cannot be merged again.
    with pytest.raises(ServiceError):
        service.merge_boards(
            general.id, literature.id, new_name="再来一次", new_brief="", keep_thread_ids=set()
        )
    with pytest.raises(ServiceError):
        service.merge_boards(
            merged.id, merged.id, new_name="同名", new_brief="", keep_thread_ids=set()
        )


def test_merge_news_and_normal_moves_rss_feeds(service):
    news = service.get_board("brd_news")
    music = service.get_board("brd_music")
    feed = service.add_feed(news.id, "https://example.test/merge-feed.xml")
    thread_id = service.create_thread(music.id, "音乐串", "正文")
    merged = service.merge_boards(
        news.id,
        music.id,
        new_name="新闻与音乐",
        new_brief="合并后的新闻音乐版",
        keep_thread_ids={thread_id},
    )
    assert merged.kind == "news"
    feeds = service.list_feeds()
    assert len(feeds) == 1 and feeds[0].id == feed.id and feeds[0].board_id == merged.id
    assert service.get_thread(thread_id).board_id == merged.id
    assert news.id not in {b.id for b in service.list_boards()}
    assert music.id not in {b.id for b in service.list_boards()}


def test_style_crud_default_and_thread_override_enter_the_prompt(service):
    styles = service.list_styles()
    assert len(styles) == 4
    assert sum(1 for style in styles if style.is_default) == 1
    default = next(style for style in styles if style.is_default)
    assert default.id == "sty_natural"
    with pytest.raises(ServiceError):
        service.create_style("短句省流", "重复的名字")

    custom = service.create_style("我的超短句", "只用很短的口语短句。")
    assert custom.is_default is False
    service.update_style(custom.id, "我的更短句", "每句不超过十五个字，不用比喻。")
    service.set_default_style(custom.id)
    styles = service.list_styles()
    assert sum(1 for style in styles if style.is_default) == 1
    assert service.resolve_style("").id == custom.id

    thread_id = service.create_thread("brd_general", "文风测试", "正文")
    service.set_thread_style(thread_id, "sty_terse", "不要用比喻，也别用感叹号。")
    thread = service.get_thread(thread_id)
    assert thread.style_id == "sty_terse"
    assert thread.style_prompt == "不要用比喻，也别用感叹号。"

    service.ensure_open(thread_id)
    job = service.claim_next_job()
    fake = SmartFakeLLM()
    assert GenerationRunner(service, fake).run(job) is True
    system_prompt = fake.calls[0][0]["content"]
    assert "更短、更省" in system_prompt  # the thread's chosen preset
    assert "不要用比喻" in system_prompt  # the thread's extra instruction
    assert "去 AI 味" in system_prompt  # base global style guard
    assert "更短句" not in system_prompt  # custom default is overridden by the thread choice

    # Threads with no explicit style inherit the global default.
    other_thread = service.create_thread("brd_general", "继承默认文风", "正文")
    service.ensure_open(other_thread)
    job2 = service.claim_next_job()
    fake2 = SmartFakeLLM()
    assert GenerationRunner(service, fake2).run(job2) is True
    assert "每句不超过十五个字" in fake2.calls[0][0]["content"]

    service.delete_style("sty_terse")
    assert service.get_thread(thread_id).style_id == ""  # falls back to the default
    assert service.resolve_style(service.get_thread(thread_id).style_id).id == custom.id
    service.delete_style(custom.id)
    assert sum(1 for style in service.list_styles() if style.is_default) == 1
    with pytest.raises(ServiceError):
        service.set_thread_style(thread_id, "not-a-style", "")
    with pytest.raises(ServiceError):
        service.set_thread_style(thread_id, "", "x" * 2001)
