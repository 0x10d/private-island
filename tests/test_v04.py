from __future__ import annotations

import base64
import json
import re
import sqlite3

import pytest

from conftest import FakeLLM, SmartFakeLLM, replies_bundle
from island.attachments import ImageError
from island.db import Database
from island.generation import GenerationRunner, drain_jobs
from island.prompts import build_messages
from island.service import IslandService, ServiceError
from island.tui.screens import render_body_text


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z3i0AAAAASUVORK5CYII="
)


@pytest.fixture()
def service(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    return IslandService(db)


def _message_text(message) -> str:
    content = message["content"]
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content)


def test_op_continue_keeps_same_identity_persona_and_retention(service):
    service.enqueue_stub_ideas("brd_creation", 1)
    drain_jobs(service, SmartFakeLLM())
    stub = next(thread for thread in service.list_threads("brd_creation") if thread.is_stub)
    service.ensure_open(stub.id)
    assert GenerationRunner(service, SmartFakeLLM()).run(service.claim_next_job()) is True
    thread = service.get_thread(stub.id)
    op_id, op_code = thread.author_id, thread.author_code
    assert op_id and thread.author_kind == "ephemeral"
    original_posts = service.list_posts(stub.id)
    assert [post.no for post in original_posts] == [1, 2, 3]
    identity_count = sqlite3.connect(service.db.path).execute("SELECT COUNT(*) FROM identities").fetchone()[0]

    job_id = service.request_op_continue(stub.id)
    assert service.request_op_continue(stub.id) == job_id  # coalesced while active
    job = service.claim_next_job()
    assert job is not None and job.kind == "op_continue"
    user_prompt = _message_text(build_messages(service, job)[-1])
    assert "楼主自己已经发过的内容" in user_prompt
    assert "你是谁" in user_prompt and op_code in user_prompt
    assert thread.code in user_prompt
    assert GenerationRunner(service, SmartFakeLLM()).run(job) is True
    posts = service.list_posts(stub.id)
    assert [post.no for post in posts] == [1, 2, 3, 4]
    continuation = posts[-1]
    assert continuation.author_id == op_id
    assert continuation.author_code == op_code
    assert continuation.author_kind == "ephemeral"
    assert continuation.origin == "ai"
    assert "楼主接着" in continuation.body
    after = service.get_thread(stub.id)
    assert after.op_persona.startswith("同一个谨慎而好奇的写作者")
    assert after.author_id == op_id and after.last_activity_at >= thread.last_activity_at
    assert sqlite3.connect(service.db.path).execute("SELECT COUNT(*) FROM identities").fetchone()[0] == identity_count

    # Keeping the OP carries its multiple posts and temporary persona into the profile.
    service.promote_identity(op_id)
    identity = service.get_identity(op_id)
    assert identity.kind == "resident" and identity.state == "active"
    assert identity.bio == after.op_persona
    history = service.get_history(op_id)
    assert {item.no for item in history} >= {1, 4}
    assert identity.total_posts >= 2
    # A resident OP can still continue; the same id is still used.
    second_job_id = service.request_op_continue(stub.id)
    second = service.claim_next_job()
    assert second.kind == "op_continue" and second.id == second_job_id
    assert GenerationRunner(service, SmartFakeLLM()).run(second) is True
    assert service.list_posts(stub.id)[-1].author_id == op_id

    owner_thread = service.create_thread("brd_general", "我自己的串", "正文")
    with pytest.raises(ServiceError):
        service.request_op_continue(owner_thread)


def test_image_attachments_and_multimodal_messages(service, tmp_path):
    png = tmp_path / "picture.png"
    png.write_bytes(TINY_PNG)
    bad = tmp_path / "not-image.txt"
    bad.write_text("hello", encoding="utf-8")

    thread_id = service.create_thread(
        "brd_general", "带图的帖子", "请先看这张图。", image_path=str(png)
    )
    first = service.list_posts(thread_id)[0]
    assert len(first.images) == 1
    image = first.images[0]
    assert image.filename == "picture.png" and image.mime == "image/png"
    assert image.size == len(TINY_PNG) and (service.images_dir / image.stored_name).exists()
    service.add_owner_reply(thread_id, "再看这张。", image_path=str(png))
    second = service.list_posts(thread_id)[1]
    assert len(second.images) == 1 and second.images[0].stored_name == image.stored_name

    thread_count = len(service.list_threads("brd_general"))
    with pytest.raises(ImageError):
        service.create_thread("brd_general", "坏图片", "正文", image_path=str(bad))
    assert len(service.list_threads("brd_general")) == thread_count
    with pytest.raises(ImageError):
        service.add_owner_reply(thread_id, "坏回复", image_path=str(tmp_path / "missing.png"))
    assert len(service.list_posts(thread_id)) == 2

    service.ensure_open(thread_id)
    job = service.claim_next_job()
    messages = build_messages(service, job)
    user = messages[-1]["content"]
    assert isinstance(user, list)
    text = "\n".join(part["text"] for part in user if part["type"] == "text")
    assert "图片输入" in text
    assert "[图片附件：picture.png]" in text
    assert "请直接看图回答" in text
    image_parts = [part for part in user if part["type"] == "image_url"]
    assert len(image_parts) == 2
    data_url = image_parts[0]["image_url"]["url"]
    assert data_url.startswith("data:image/png;base64,")
    assert base64.b64decode(data_url.split(",", 1)[1]).startswith(b"\x89PNG\r\n\x1a\n")
    assert GenerationRunner(service, SmartFakeLLM()).run(job) is True
    assert len(service.list_posts(thread_id)) == 4


def test_thread_codes_cross_references_and_invalid_reference_repair(service):
    a = service.create_thread("brd_general", "串A", "A 的一楼")
    b = service.create_thread("brd_music", "串B", "B 的一楼")
    ta, tb = service.get_thread(a), service.get_thread(b)
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{8}", ta.code)
    assert ta.code != tb.code and len(ta.code) == 8
    assert service.get_thread_by_code(tb.code.lower()).id == b
    service.add_owner_reply(b, "B 的二楼")

    service.add_owner_reply(a, f"看 >>{tb.code} 和 >>{tb.code}/No.2 以及 >>No.1")
    owner_post = service.list_posts(a)[1]
    with sqlite3.connect(service.db.path) as conn:
        rows = {
            (row[0], int(row[1]))
            for row in conn.execute(
                "SELECT quoted_thread_id, quoted_no FROM quotes WHERE post_id = ?", (owner_post.id,)
            )
        }
    assert (b, 1) in rows and (b, 2) in rows and (a, 1) in rows
    # list_posts only shows same-thread quote numbers; cross-thread refs stay inline links.
    assert 1 in owner_post.quotes and 2 not in owner_post.quotes

    # AI-authored cross reference: valid and stored atomically with the post.
    service.ensure_open(a)
    job = service.claim_next_job()
    bundle = replies_bundle(
        a,
        [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "body": f"也看看 >>{tb.code}/No.2 这条。",
            }
        ],
    )
    assert GenerationRunner(service, FakeLLM([bundle])).run(job) is True
    added = service.list_posts(a)[-1]
    with sqlite3.connect(service.db.path) as conn:
        assert conn.execute(
            "SELECT 1 FROM quotes WHERE post_id = ? AND quoted_thread_id = ? AND quoted_no = 2",
            (added.id, b),
        ).fetchone() is not None

    # The prompt offers recent other threads as candidates; hallucinated codes fail validation and repair.
    c = service.create_thread("brd_creation", "串C", "C 的一楼")
    service.ensure_open(c)
    job_c = service.claim_next_job()
    before = build_messages(service, job_c)
    joined = _message_text(before[-1])
    assert "可以引用的其他串" in joined
    assert tb.code in joined and ta.code in joined
    bad = replies_bundle(
        c,
        [{"ref": "r1", "as": {"type": "new"}, "body": "看看 >>ZZZZZZZZ 这个串。"}],
    )
    good = replies_bundle(c)
    fake = FakeLLM([bad, good])
    assert GenerationRunner(service, fake).run(job_c) is True
    assert len(fake.calls) == 2
    assert "不存在的串号" in _message_text(fake.calls[1][-1])
    assert ">>ZZZZZZZZ" not in service.list_posts(c)[-1].body

    code = tb.code
    text = render_body_text(f"前 >>{code}/No.2 后 >>No.3")
    actions = [
        span.style.meta.get("@click")
        for span in text.spans
        if isinstance(span.style, object) and getattr(span.style, "meta", None)
    ]
    assert f"screen.open_reference('{code}/No.2')" in actions
    assert "screen.open_reference('No.3')" in actions

    service.delete_thread(b)
    with pytest.raises(ServiceError):
        service.get_thread_by_code(code)


def test_weekly_report_is_manual_compressed_and_can_be_board_scoped(service):
    with pytest.raises(ServiceError):
        service.request_weekly_report("brd_music")
    creation = service.create_thread("brd_creation", "创作卡点", "写到第二幕卡住了。")
    service.add_owner_reply(creation, "我后来换了个开头。")
    music = service.create_thread("brd_music", "单曲循环", "这周一直在听同一首歌。")
    t1, t2 = service.get_thread(creation), service.get_thread(music)

    job_id = service.request_weekly_report(None)
    assert service.request_weekly_report(None) == job_id
    job = service.claim_next_job()
    assert job is not None and job.kind == "weekly_report"
    prompt = _message_text(build_messages(service, job)[-1])
    assert t1.code in prompt and t2.code in prompt
    assert "发言总数 3" in prompt and "有发言的串 2" in prompt
    fake = SmartFakeLLM()
    assert GenerationRunner(service, fake).run(job) is True
    assert service.get_job(job_id).status == "done"
    reports = service.list_reports()
    assert len(reports) == 1
    report = reports[0]
    assert report.title == "测试周报 · 本周回声"
    assert report.scope_name == "全岛" and report.scope_board_id is None
    assert t1.code in report.body
    stats = json.loads(report.stats_json)
    assert stats["posts"] == 3 and stats["active_threads"] == 2 and stats["new_threads"] == 2
    assert report.period_start < report.period_end

    # A board-scoped weekly report only feeds that board's threads to the model.
    scoped_job_id = service.request_weekly_report("brd_creation")
    scoped_job = service.claim_next_job()
    scoped_prompt = _message_text(build_messages(service, scoped_job)[-1])
    assert "创作卡点" in scoped_prompt and "单曲循环" not in scoped_prompt
    assert "版块「创作」" in scoped_prompt
    assert GenerationRunner(service, SmartFakeLLM()).run(scoped_job) is True
    assert len(service.list_reports("brd_creation")) == 2
    assert len(service.list_reports("brd_music")) == 1  # only the global report
    scoped = next(r for r in service.list_reports("brd_creation") if r.scope_board_id == "brd_creation")
    assert scoped.scope_name == "创作" and scoped.job_id == scoped_job_id

    # A report citing a nonexistent thread code is rejected and sent back for repair.
    third_id = service.request_weekly_report("brd_creation")
    third_job = service.claim_next_job()
    bad = {
        "schema": "island.content/v1",
        "kind": "weekly_report",
        "title": "坏周报",
        "body": "这份周报引用了一个不存在的串号 >>ZZZZZZZZ，需要被修复。",
        "thread_codes": ["ZZZZZZZZ"],
    }
    good = {
        "schema": "island.content/v1",
        "kind": "weekly_report",
        "title": "修好的周报",
        "body": "修好后的周报引用一个真实存在的串号 >>" + t1.code + "，内容超过二十字。",
        "thread_codes": [t1.code],
    }
    fake3 = FakeLLM([bad, good])
    assert GenerationRunner(service, fake3).run(third_job) is True
    assert len(fake3.calls) == 2
    assert "不存在的串号" in _message_text(fake3.calls[1][-1])
    assert service.get_job(third_id).status == "done"
