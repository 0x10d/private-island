from __future__ import annotations

import json
import re

import pytest

from island.context import AppContext
from island.contract import RepliesBundle, ThreadOpenBundle, ThreadStubBundle, parse_bundle
from island.generation import GenerationRunner
from island.llm import ChatResult
from island.service import IslandService
from island.db import Database

from conftest import FakeLLM, SmartFakeLLM, open_bundle, replies_bundle, stub_bundle


@pytest.fixture()
def service(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    return IslandService(db)


def run_job(service: IslandService, fake: FakeLLM):
    job = service.claim_next_job()
    assert job is not None
    ok = GenerationRunner(service, fake).run(job)
    return job, ok


def test_default_boards_and_seed_idempotent(tmp_path):
    db = Database(tmp_path / "island.db")
    db.initialize()
    db.initialize()
    service = IslandService(db)
    boards = service.list_boards()
    assert len(boards) == 12
    names = [board.name for board in boards]
    for expected in ("综合", "新闻", "创作", "文学", "语言学", "音乐", "历史", "技术"):
        assert expected in names
    assert all(board.brief for board in boards)
    assert next(board for board in boards if board.name == "新闻").kind == "news"

    new_board = service.create_board("天文学", "星星、行星与宇宙学。")
    assert len(service.list_boards()) == 13
    assert new_board.slug.startswith("board-")
    with pytest.raises(Exception):
        service.create_board("天文学", "重复")


def test_thread_initial_generation_is_lazy_and_persistent(service):
    board = service.get_board("brd_general")
    thread_id = service.create_thread(board.id, "终端为什么让人安心", "可能是它足够确定。")
    assert service.list_posts(thread_id)[0].body == "可能是它足够确定。"

    queued = service.ensure_open(thread_id)
    assert queued is not None
    assert service.ensure_open(thread_id) is None  # already queued
    assert service.claim_next_job().kind == "initial_replies"

    fake = FakeLLM([replies_bundle(thread_id)])
    job = service.claim_next_job()
    assert job is None

    # The job we claimed above is still running; finish it with the runner.
    job = service.get_job(queued)
    assert job is not None and job.status == "running"
    assert GenerationRunner(service, fake).run(job) is True

    posts = service.list_posts(thread_id)
    assert [p.no for p in posts] == [1, 2, 3]
    assert posts[1].author_kind == "ephemeral"
    assert re.fullmatch(r"[a-z]{6}", posts[1].author_code)
    assert posts[1].quotes == [1]
    assert posts[2].reply_to_no == 2
    assert service.get_thread(thread_id).initial_generated == 1
    assert service.get_job(queued).status == "done"
    assert service.ensure_open(thread_id) is None
    assert service.claim_next_job() is None

    # Re-enter: history stays, nothing is generated again.
    assert service.ensure_open(thread_id) is None
    assert len(service.list_posts(thread_id)) == 3


def test_ephemeral_accounts_are_single_use(service):
    thread_id = service.create_thread("brd_general", "一号一号", "正文")
    service.ensure_open(thread_id)
    claimed = service.claim_next_job()
    assert GenerationRunner(service, FakeLLM([replies_bundle(thread_id)])).run(claimed)
    ephemeral_ids = {p.author_id for p in service.list_posts(thread_id) if p.author_kind == "ephemeral"}
    assert len(ephemeral_ids) == 2
    for identity_id in ephemeral_ids:
        identity = service.get_identity(identity_id)
        assert identity.kind == "ephemeral"
        assert identity.state == "retired"
        assert identity.total_posts == 1


def test_stub_is_materialized_only_when_opened(service):
    board = service.get_board("brd_literature")
    job_id = service.enqueue_stub_ideas(board.id, count=2)
    claimed = service.claim_next_job()
    assert claimed.kind == "stub_ideas"
    fake = FakeLLM([stub_bundle(board.slug, 2)])
    assert GenerationRunner(service, fake).run(claimed) is True
    assert service.get_job(job_id).status == "done"
    stubs = [thread for thread in service.list_threads(board.id) if thread.is_stub]
    assert len(stubs) == 2
    for stub in stubs:
        assert stub.author_id is None
        assert stub.post_count == 0

    stub = stubs[0]
    open_job_id = service.ensure_open(stub.id)
    assert open_job_id is not None
    assert service.ensure_open(stub.id) is None
    claimed = service.claim_next_job()
    assert claimed.kind == "open_stub"
    fake = FakeLLM([open_bundle(stub.id)])
    assert GenerationRunner(service, fake).run(claimed) is True
    opened = service.get_thread(stub.id)
    assert opened.stage == "published"
    assert opened.initial_generated == 1
    posts = service.list_posts(stub.id)
    assert [p.no for p in posts] == [1, 2, 3]
    assert posts[0].body == "这是被点开之后生成的一楼正文。"
    assert posts[0].author_kind == "ephemeral"
    assert service.ensure_open(stub.id) is None


def test_resident_promotion_profile_and_cross_board_voice(service):
    thread_id = service.create_thread("brd_general", "留住一个声音", "正文")
    service.ensure_open(thread_id)
    claimed = service.claim_next_job()
    assert GenerationRunner(service, FakeLLM([replies_bundle(thread_id)])).run(claimed)
    ephemeral_post = service.list_posts(thread_id)[1]

    service.promote_identity(ephemeral_post.author_id)
    resident = service.get_identity(ephemeral_post.author_id)
    assert resident.kind == "resident"
    assert resident.state == "active"
    assert resident.has_profile
    assert resident.code == ephemeral_post.author_code
    assert service.list_residents()[0].code == resident.code

    service.update_resident_profile(
        resident.id,
        bio="喜欢研究界面为什么让人安心。",
        traits=["冷静", "爱追问"],
        voice="短句。",
        interests=["终端", "排版"],
        memory_md="记得那串里有人说界面气质。",
    )
    resident = service.get_identity(resident.id)
    assert resident.bio.startswith("喜欢研究")
    assert resident.traits == ["冷静", "爱追问"]

    # Another board: the same resident code is allowed to speak again.
    other_thread = service.create_thread("brd_music", "一首循环的歌", "很久没换歌了。")
    service.ensure_open(other_thread)
    claimed = service.claim_next_job()
    bundle = replies_bundle(
        other_thread,
        [
            {
                "ref": "r1",
                "as": {"type": "resident", "code": resident.code},
                "reply_to": "op",
                "body": "常驻岛民来另一个版块说一句。",
                "stance": "补充",
            }
        ],
    )
    assert GenerationRunner(service, FakeLLM([bundle])).run(claimed)
    history = service.get_history(resident.id)
    assert len(history) == 2
    assert {item.board_name for item in history} == {"综合", "音乐"}
    assert service.list_residents()[0].total_posts == 2


def test_invalid_bundle_is_repaired_then_failed_without_partial_posts(service):
    thread_id = service.create_thread("brd_general", "校验测试", "正文")
    service.ensure_open(thread_id)
    job = service.claim_next_job()
    bad = replies_bundle(
        thread_id,
        [{"ref": "r1", "as": {"type": "resident", "code": "zzzzzz"}, "body": "不存在的岛民"}],
    )
    good = replies_bundle(thread_id)
    fake = FakeLLM([bad, good])
    assert GenerationRunner(service, fake).run(job) is True
    assert len(fake.calls) == 2
    assert "不在名册中" in fake.calls[1][-1]["content"]
    assert len(service.list_posts(thread_id)) == 3

    # A permanent failure leaves no partial content and can be retried.
    service.request_manual_summon(thread_id)
    job2 = service.claim_next_job()
    invalid = {"schema": "island.content/v1", "kind": "replies", "thread": thread_id, "items": [{"ref": "r1"}]}
    fake2 = FakeLLM([invalid, invalid, invalid])
    assert GenerationRunner(service, fake2).run(job2) is False
    assert service.get_job(job2.id).status == "failed"
    assert len(service.list_posts(thread_id)) == 3
    assert "没有通过内容校验" in service.get_job(job2.id).error

    retried = service.retry_last_failed(thread_id)
    assert retried == job2.id
    job3 = service.claim_next_job()
    assert job3.id == job2.id
    assert GenerationRunner(service, FakeLLM([replies_bundle(thread_id)])).run(job3) is True
    assert len(service.list_posts(thread_id)) == 5
    assert service.get_job(job2.id).status == "done"


def test_queue_coalesces_during_generation(service):
    thread_id = service.create_thread("brd_general", "排队测试", "正文")
    first = service.ensure_open(thread_id)
    assert first
    assert service.request_manual_summon(thread_id) == first  # merged with queued initial job
    assert len(service.jobs_for_target(thread_id)) == 1

    running = service.claim_next_job()
    assert running.id == first and running.status == "running"
    manual_a = service.request_manual_summon(thread_id)
    manual_b = service.request_manual_summon(thread_id)
    assert manual_a == manual_b
    assert manual_a != first
    service.add_owner_reply(thread_id, "我又补了一句。", auto_generate=True)
    assert len(service.jobs_for_target(thread_id)) == 2  # running initial + one merged waiting batch

    assert GenerationRunner(service, FakeLLM([replies_bundle(thread_id)])).run(running)
    second = service.claim_next_job()
    assert second.id == manual_a
    # The waiting batch is still just one batch even though it was triggered three times.
    assert GenerationRunner(service, FakeLLM([replies_bundle(thread_id)])).run(second)
    assert service.claim_next_job() is None
    nos = [post.no for post in service.list_posts(thread_id)]
    assert nos == list(range(1, len(nos) + 1))
    assert len(nos) == 6  # OP + my reply + 2 + 2


def test_stub_bundle_wrong_board_is_rejected(service):
    board = service.get_board("brd_general")
    service.enqueue_stub_ideas(board.id)
    job = service.claim_next_job()
    fake = FakeLLM([stub_bundle(board.slug, 1), stub_bundle(board.slug, 1)])
    # Make the first response target the wrong board so the validator asks for a repair.
    fake.responses[0]["board"] = "music"
    assert GenerationRunner(service, fake).run(job) is True
    assert len(fake.calls) == 2
    assert len([t for t in service.list_threads(board.id) if t.is_stub]) == 1


def test_contract_rejects_duplicate_refs_and_unknown_kind():
    with pytest.raises(Exception):
        parse_bundle(
            {
                "schema": "island.content/v1",
                "kind": "replies",
                "thread": "th_x",
                "items": [
                    {"ref": "r1", "as": {"type": "new"}, "body": "a"},
                    {"ref": "r1", "as": {"type": "new"}, "body": "b"},
                ],
            }
        )
    with pytest.raises(Exception):
        parse_bundle({"schema": "island.content/v1", "kind": "other"})
    bundle = parse_bundle(replies_bundle("th_x"))
    assert isinstance(bundle, RepliesBundle)
    assert isinstance(parse_bundle(stub_bundle("general")), ThreadStubBundle)


def test_chat_completion_client_with_mock_transport():
    import httpx

    from island.llm import OpenAICompatibleClient, chat_completions_url

    assert chat_completions_url("https://api.deepseek.com") == "https://api.deepseek.com/chat/completions"
    assert chat_completions_url("https://x.test/v1/") == "https://x.test/v1/chat/completions"

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"ok": True})}}],
                "usage": {"total_tokens": 7},
            },
        )

    client = OpenAICompatibleClient(
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    result = client.complete([{"role": "user", "content": "hi"}])
    assert json.loads(result.content) == {"ok": True}
    assert result.usage == {"total_tokens": 7}
    assert seen["url"] == "https://api.deepseek.com/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["model"] == "deepseek-chat"
    assert seen["body"]["response_format"] == {"type": "json_object"}
