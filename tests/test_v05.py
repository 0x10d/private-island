from __future__ import annotations

import json
import sqlite3

import pytest

from conftest import FakeLLM, replies_bundle
from island.config import MemorySecretStore, Settings, SettingsStore
from island.context import AppContext
from island.db import Database
from island.drafting import (
    DraftContinuationError,
    append_continuation,
    continue_draft,
)
from island.generation import GenerationRunner
from island.prompts import DEFAULT_WEEKLY_REPORT_TEMPLATE, build_messages
from island.service import IslandService, ServiceError


@pytest.fixture()
def service(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    return IslandService(db)


def _new_pair_bundle(thread_id: str, memory_one: str = "较真的编辑", memory_two: str = "温和的旁观者") -> dict:
    return replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "body": "第一位岛民的开场。",
                "stance": "补充",
                "memory": memory_one,
            },
            {
                "ref": "r2",
                "as": {"type": "new"},
                "reply_to": "r1",
                "body": "第二位岛民接话。",
                "stance": "附和",
                "memory": memory_two,
            },
        ],
    )


def _seed_cast(service: IslandService) -> tuple[str, str, str]:
    thread_id = service.create_thread("brd_general", "串内记忆测试", "这是楼主写的一楼。")
    service.ensure_open(thread_id)
    job = service.claim_next_job()
    assert job is not None and job.kind == "initial_replies"
    assert GenerationRunner(service, FakeLLM([_new_pair_bundle(thread_id)])).run(job) is True
    posts = service.list_posts(thread_id)
    assert [post.no for post in posts] == [1, 2, 3]
    return thread_id, posts[1].author_code, posts[2].author_code


def test_cast_memory_pending_reply_and_manual_summon_count(service):
    thread_id, code_one, code_two = _seed_cast(service)
    cast = {member.code: member for member in service.list_thread_cast(thread_id)}
    assert set(cast) == {code_one, code_two}
    assert cast[code_one].memory == "较真的编辑" and cast[code_one].kind == "ephemeral"
    assert cast[code_one].post_count == 1 and cast[code_one].pending is False

    # Replying to a particular islander remembers her and gives her the next reply slot.
    owner_no = service.add_owner_reply(
        thread_id, "我想问问第一位岛民。", reply_to_no=2, auto_generate=False
    )
    cast = {member.code: member for member in service.list_thread_cast(thread_id)}
    assert cast[code_one].pending is True and cast[code_one].pending_target_no == owner_no

    job_id = service.request_manual_summon(thread_id, 4)
    job = service.claim_next_job()
    assert job is not None and job.id == job_id and job.kind == "manual_summon"
    assert json.loads(job.payload_json)["count"] == 4
    prompt = build_messages(service, job)[-1]["content"]
    assert "必须在本批回复「我」的岛民" in prompt
    assert f'as={{"type":"cast","code":"{code_one}"}}' in prompt
    assert f'reply_to="no:{owner_no}"' in prompt
    assert "3–5 位岛民" in prompt
    assert "本串记忆：较真的编辑" in prompt

    bad = replies_bundle(thread_id)  # forgets the required islander
    good = replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "cast", "code": code_one},
                "reply_to": f"no:{owner_no}",
                "body": "我回答你：这要分两层看。",
                "stance": "补充",
                "memory": "更耐心的编辑，愿意把问题拆开讲。",
            },
            {
                "ref": "r2",
                "as": {"type": "cast", "code": code_two},
                "reply_to": "r1",
                "body": "我也接着补充一点。",
                "stance": "附和",
            },
        ],
    )
    fake = FakeLLM([bad, good])
    assert GenerationRunner(service, fake).run(job) is True
    assert len(fake.calls) == 2
    assert "【必须回应】" in fake.calls[1][-1]["content"]

    posts = service.list_posts(thread_id)
    assert posts[-2].author_code == code_one and posts[-2].reply_to_no == owner_no
    assert posts[-1].author_code == code_two
    cast = {member.code: member for member in service.list_thread_cast(thread_id)}
    assert cast[code_one].pending is False
    assert cast[code_one].memory == "更耐心的编辑，愿意把问题拆开讲。"
    # Empty memory from the second cast reply does not erase the earlier memory.
    assert cast[code_two].memory == "温和的旁观者"
    with sqlite3.connect(service.db.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM thread_pending_replies WHERE thread_id = ?", (thread_id,)).fetchone()[0] == 0


def test_my_replies_need_a_returning_voice_and_pending_can_be_auto_answered(service):
    thread_id, code_one, code_two = _seed_cast(service)

    service.add_owner_reply(thread_id, "直接回应第一位。", reply_to_no=2, auto_generate=True, delay_seconds=0)
    job = service.claim_next_job()
    assert job.kind == "after_my_reply"
    prompt = build_messages(service, job)[-1]["content"]
    assert f'as={{"type":"cast","code":"{code_one}"}}' in prompt
    good = replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "cast", "code": code_one},
                "reply_to": "no:4",
                "body": "收到，我来接这一问。",
                "stance": "补充",
            }
        ],
    )
    assert GenerationRunner(service, FakeLLM([good])).run(job) is True
    assert not any(member.pending for member in service.list_thread_cast(thread_id))

    # A general direct floor from me does not target anyone, but the batch still cannot be all-new
    # while this thread has remembered islanders.
    service.add_owner_reply(thread_id, "我再补一句，没有 @ 谁。", auto_generate=True, delay_seconds=0)
    job2 = service.claim_next_job()
    assert job2.kind == "after_my_reply"
    all_new = replies_bundle(thread_id)
    one_old = replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "cast", "code": code_two},
                "reply_to": "op",
                "body": "还是我来接一句。",
                "stance": "补充",
            },
            {"ref": "r2", "as": {"type": "new"}, "reply_to": "r1", "body": "新来的插一句。"},
        ],
    )
    fake = FakeLLM([all_new, one_old])
    assert GenerationRunner(service, fake).run(job2) is True
    assert len(fake.calls) == 2
    assert "至少让一位 cast 或 resident" in fake.calls[1][-1]["content"]
    assert service.list_posts(thread_id)[-2].author_code == code_two


def test_pending_residents_can_exceed_the_normal_resident_batch_limit(service):
    thread_id, code_one, code_two = _seed_cast(service)
    cast = {member.code: member for member in service.list_thread_cast(thread_id)}
    service.promote_identity(cast[code_one].identity_id)
    service.promote_identity(cast[code_two].identity_id)
    service.add_owner_reply(thread_id, "两位常驻都来回答一下。", reply_to_no=2, auto_generate=True, delay_seconds=0)
    # Only one was addressed; request a second resident voluntarily in the same batch.
    job = service.claim_next_job()
    assert job.kind == "after_my_reply"
    two_residents = replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "resident", "code": code_one},
                "reply_to": "no:4",
                "body": "被点到的常驻先答。",
                "stance": "补充",
            },
            {
                "ref": "r2",
                "as": {"type": "resident", "code": code_two},
                "reply_to": "r1",
                "body": "另一位常驻也来补一句。",
                "stance": "补充",
            },
        ],
    )
    fake = FakeLLM([two_residents])
    assert GenerationRunner(service, fake).run(job) is True
    assert {post.author_code for post in service.list_posts(thread_id)[-2:]} == {code_one, code_two}


def test_speaker_continue_keeps_the_same_islander_and_updates_memory(service):
    thread_id, code_one, code_two = _seed_cast(service)
    with pytest.raises(ServiceError):
        service.request_speaker_continue(thread_id, 1)  # my own floor
    first_job = service.request_speaker_continue(thread_id, 2)
    assert service.request_speaker_continue(thread_id, 2) == first_job
    job = service.claim_next_job()
    assert job is not None and job.kind == "speaker_continue" and job.id == first_job
    prompt = build_messages(service, job)[-1]["content"]
    assert f"你是 {code_one}" in prompt
    assert "接着你在 No.2 的发言继续写一条新回复" in prompt
    assert f"as 必须是 {json.dumps({'type': 'cast', 'code': code_one}, ensure_ascii=False)}" in prompt

    wrong = replies_bundle(
        thread_id,
        [
            {"ref": "r1", "as": {"type": "new"}, "reply_to": "no:2", "body": "换个新岛民。"},
        ],
    )
    right = replies_bundle(
        thread_id,
        [
            {
                "ref": "r1",
                "as": {"type": "cast", "code": code_one},
                "reply_to": "no:2",
                "body": "接着刚才的：还有一点我上次没讲清楚。",
                "stance": "补充",
                "memory": "会顺着自己前面的话补充的较真编辑。",
            }
        ],
    )
    fake = FakeLLM([wrong, right])
    assert GenerationRunner(service, fake).run(job) is True
    assert len(fake.calls) == 2
    assert "不能换成一个新岛民" in fake.calls[1][-1]["content"]
    new_post = service.list_posts(thread_id)[-1]
    assert new_post.author_code == code_one and new_post.reply_to_no == 2
    assert "还有一点我上次没讲清楚" in new_post.body
    cast = {member.code: member for member in service.list_thread_cast(thread_id)}
    assert cast[code_one].memory == "会顺着自己前面的话补充的较真编辑。"


def test_owner_draft_continue_is_one_shot_and_does_not_post(service, tmp_path):
    ctx = AppContext.create(
        tmp_path, secrets=MemorySecretStore("sk-test"), client_factory=lambda s, k: fake
    )
    thread_id = ctx.service.create_thread("brd_general", "草稿续写的问题", "这是楼主的一楼。")
    ctx.service.add_owner_reply(thread_id, "这是别人回的一句。")
    fake = FakeLLM(
        [
            {
                "schema": "island.content/v1",
                "kind": "draft_continue",
                "continuation": "，不过我还想补一个具体的例子。",
            }
        ]
    )
    posts_before = len(ctx.service.list_posts(thread_id))
    continuation = continue_draft(ctx, "我觉得这个方法能用", thread_id=thread_id, reply_to_no=1)
    assert continuation == "，不过我还想补一个具体的例子。"
    prompt = fake.calls[0][-1]["content"]
    assert "我觉得这个方法能用" in prompt
    assert "草稿续写的问题" in prompt and "No.1" in prompt
    assert len(ctx.service.list_posts(thread_id)) == posts_before
    assert append_continuation("我觉得这个方法能用", continuation) == "我觉得这个方法能用，不过我还想补一个具体的例子。"
    assert append_continuation("hello", "world") == "hello world"
    assert append_continuation("已有文字\n", "继续") == "已有文字\n继续"

    fake.responses.append({"schema": "island.content/v1", "kind": "wrong", "continuation": "x"})
    with pytest.raises(DraftContinuationError):
        continue_draft(ctx, "还有一点")
    with pytest.raises(DraftContinuationError):
        continue_draft(ctx, "   ")
    no_key = AppContext.create(
        tmp_path / "nokey", secrets=MemorySecretStore(None), client_factory=lambda s, k: fake
    )
    with pytest.raises(DraftContinuationError):
        continue_draft(no_key, "还没有 Key 的草稿")


def test_weekly_report_code_template_and_islander_citations(service):
    first = service.create_thread("brd_general", "本周讨论串", "第一串的一楼。")
    service.add_owner_reply(first, "第一串的二楼补充。")
    second = service.create_thread("brd_music", "本周音乐串", "第二串的一楼。")
    t1, t2 = service.get_thread(first), service.get_thread(second)

    job_id = service.request_weekly_report(None)
    job = service.claim_next_job()
    assert job is not None and job.id == job_id and job.kind == "weekly_report"
    prompt = build_messages(service, job)[-1]["content"]
    assert "周报写作模板" in prompt and "每个看点都要尽量落到具体串或楼层" in prompt
    assert t1.code in prompt and t2.code in prompt

    bad = {
        "schema": "island.content/v1",
        "kind": "weekly_report",
        "title": "没有引用具体串的周报",
        "body": "这一周大家聊了很多有趣的内容，但这段摘要没有落到任何具体串上。",
        "thread_codes": [],
    }
    good = {
        "schema": "island.content/v1",
        "kind": "weekly_report",
        "title": "本周回声 · 两串观察",
        "body": f"本周先看 >>{t1.code}/No.2 的补充，再听 >>{t2.code} 的一楼。两处都在谈具体经验。",
        "thread_codes": [t1.code, t2.code],
    }
    fake = FakeLLM([bad, good])
    assert GenerationRunner(service, fake).run(job) is True
    assert len(fake.calls) == 2
    assert "周报至少要引用一个具体串" in fake.calls[1][-1]["content"]
    report = service.list_reports()[0]
    assert report.code.startswith("W") and len(report.code) == 8
    assert service.get_report_by_code(report.code.lower()).id == report.id

    # All boards can now see the archived report and cite its code in their posts.
    new_thread = service.create_thread("brd_creation", "读了周报之后", "我刚看了岛上的周报。")
    service.ensure_open(new_thread)
    job3 = service.claim_next_job()
    prompt3 = build_messages(service, job3)[-1]["content"]
    assert "可引用的周报（只能使用这些周报号）" in prompt3
    assert report.code in prompt3 and "本周回声 · 两串观察" in prompt3
    reply = replies_bundle(
        new_thread,
        [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "body": f"我读了周报 >>{report.code}，里面那句关于具体经验的提醒很有用。",
                "stance": "补充",
            }
        ],
    )
    assert GenerationRunner(service, FakeLLM([reply])).run(job3) is True
    with sqlite3.connect(service.db.path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM report_citations rc JOIN posts p ON p.id = rc.post_id "
            "WHERE p.thread_id = ? AND rc.report_id = ?",
            (new_thread, report.id),
        ).fetchone()[0] == 1

    # The template is user-editable; {scope} and {period} are replaced.
    SettingsStore(service.db.path.parent).save(
        Settings(weekly_report_template="自定义周报模板：范围 {scope}，时间 {period}。必须引用具体串。")
    )
    job4_id = service.request_weekly_report(None)
    job4 = service.claim_next_job()
    prompt4 = build_messages(service, job4)[-1]["content"]
    assert "自定义周报模板：范围 全岛" in prompt4
    assert "必须引用具体串" in prompt4
    assert DEFAULT_WEEKLY_REPORT_TEMPLATE not in prompt4
    # Leave the queued job alone; this fixture is discarded.
    assert job4 is not None and job4.id == job4_id


def test_database_temp_store_does_not_depend_on_os_temp_directory(tmp_path, monkeypatch):
    db = Database(tmp_path / "island.db")
    db.initialize()
    service = IslandService(db)
    _seed_cast(service)
    with sqlite3.connect(db.path) as conn:
        conn.execute("DELETE FROM thread_cast")
        conn.commit()

    # Reproduces the startup failure where SQLite's GROUP BY backfill needed a
    # temp file and the venv Python could not create files in the OS TEMP dir.
    missing = tmp_path / "missing-temp-directory"
    monkeypatch.setenv("TEMP", str(missing))
    monkeypatch.setenv("TMP", str(missing))
    monkeypatch.setenv("TMPDIR", str(missing))
    db.initialize()
    with db.read() as conn:
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
    with sqlite3.connect(db.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM thread_cast").fetchone()[0] == 2
