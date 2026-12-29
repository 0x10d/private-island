from __future__ import annotations

import re
import time

from textual.widgets import Input, ListView, OptionList, TextArea

from conftest import SmartFakeLLM
from island.config import MemorySecretStore, Settings, SettingsStore
from island.context import AppContext
from island.tui.app import IslandApp
from island.tui.modals import (
    EditProfileScreen,
    NewThreadScreen,
    PeoplePickerScreen,
    ReplyScreen,
    SetupScreen,
)
from island.tui.management import SummonScreen
from island.tui.screens import BoardScreen, BoardsScreen, PersonScreen, ThreadScreen


async def wait_for(pilot, predicate, timeout: float = 6.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        if predicate():
            return
    raise AssertionError("timed out waiting for the TUI state")


def option_texts(option_list: OptionList) -> list[str]:
    return [str(option_list.get_option_at_index(i).prompt) for i in range(option_list.option_count)]


def make_ctx(tmp_path, secrets, client_factory=None, **overrides):
    """UI tests run with instant replies, no auto drafts, and ready-made prompts.

    This keeps the tests deterministic; production defaults are tested elsewhere.
    """
    options = dict(
        auto_reply_enabled=True,
        auto_reply_avg_minutes=0.0,
        auto_stub_enabled=False,
        warm_stub_enabled=False,
    )
    options.update(overrides)
    SettingsStore(tmp_path).save(Settings(**options))
    ctx = AppContext.create(tmp_path, secrets=secrets, client_factory=client_factory)
    with ctx.db.write() as conn:
        conn.execute(
            "UPDATE boards SET system_prompt = ?, prompt_source = 'manual'",
            (
                "这是测试版块的系统设定：岛民会围绕版块主题认真而松弛地讨论，"
                "给出具体角度、追问或轻微挑刺，不写空泛总结。",
            ),
        )
    return ctx


async def test_first_run_asks_for_api_key_then_shows_preset_boards(tmp_path):
    secrets = MemorySecretStore(None)
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, secrets, client_factory=lambda s, k: fake)
    app = IslandApp(ctx)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await wait_for(pilot, lambda: isinstance(app.screen, SetupScreen))
        setup = app.screen
        assert app.focused is not None and app.focused.id == "key"
        assert setup.query_one("#key", Input).password is True

        await pilot.click("#save")
        await pilot.pause(0.15)
        assert isinstance(app.screen, SetupScreen)  # empty key is rejected with a message
        assert "API Key" in str(setup.query_one("#setup-error").render())

        setup.query_one("#key", Input).value = "sk-test-key"
        setup.query_one("#base_url", Input).value = "https://api.deepseek.com"
        setup.query_one("#model", Input).value = "deepseek-chat"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardsScreen))
        await pilot.pause()
        assert secrets.value == "sk-test-key"
        assert ctx.settings().model == "deepseek-chat"

        boards = app.screen.query_one("#board-list", OptionList)
        texts = option_texts(boards)
        assert len(texts) == 12
        for expected in ("综合", "新闻", "创作", "文学", "语言学", "音乐", "历史", "技术"):
            assert any(expected in text for text in texts)

        # Enter opens the highlighted board (the first preset).
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        assert app.screen.board_id == "brd_general"


async def test_post_thread_summon_and_reply_through_the_tui(tmp_path):
    fake = SmartFakeLLM()
    secrets = MemorySecretStore("sk-test")
    ctx = make_ctx(tmp_path, secrets, client_factory=lambda settings, key: fake)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 48)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        await pilot.press("n")
        await wait_for(pilot, lambda: isinstance(app.screen, NewThreadScreen))
        modal = app.screen
        modal.query_one("#title", Input).value = "终端为什么让人安心"
        modal.query_one("#body", TextArea).text = "可能是它足够确定。"
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        thread_id = thread_screen.thread_id
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 3
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await pilot.pause(0.2)
        posts = ctx.service.list_posts(thread_id)
        assert [post.no for post in posts] == [1, 2, 3]
        assert posts[0].author_kind == "owner"
        assert [post.author_kind for post in posts[1:]] == ["ephemeral", "ephemeral"]
        assert all(re.fullmatch(r"[a-z]{6}", post.author_code) for post in posts[1:])
        assert ctx.service.get_thread(thread_id).initial_generated == 1
        # The thread view has rendered the generated comments.
        assert len(thread_screen.query_one("#posts").children) == 3
        assert "岛民正在写" not in str(thread_screen.query_one("#gen-status").render())

        # Manual summon adds another batch.
        await pilot.press("g")
        await wait_for(pilot, lambda: isinstance(app.screen, SummonScreen))
        app.screen.query_one("#summon-count", Input).value = "3"
        await pilot.click("#confirm")
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 5
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(thread_screen.query_one("#posts").children) == 5)

        # My reply is saved immediately; an after_my_reply job then adds replies.
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, ReplyScreen))
        app.screen.query_one("#body", TextArea).text = "我又想到一个补充。"
        await pilot.click("#save")
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 8
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        posts = ctx.service.list_posts(thread_id)
        assert [post.no for post in posts] == list(range(1, 9))
        owners = [post.no for post in posts if post.author_kind == "owner"]
        assert owners == [1, 6]
        kinds = [job.kind for job in ctx.service.jobs_for_target(thread_id)]
        assert "initial_replies" in kinds and "manual_summon" in kinds and "after_my_reply" in kinds
        assert all(job.status == "done" for job in ctx.service.jobs_for_target(thread_id))
        assert len(fake.calls) == 3


async def test_stub_open_keep_resident_and_edit_profile_through_the_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 48)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        await pilot.press("i")
        await wait_for(
            pilot,
            lambda: len([t for t in ctx.service.list_threads("brd_general") if t.is_stub]) == 2
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target("brd_general")),
        )
        await pilot.pause(0.2)
        threads = ctx.service.list_threads("brd_general")
        stub = next(thread for thread in threads if thread.is_stub)
        stub_index = next(i for i, thread in enumerate(threads) if thread.id == stub.id)
        options = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(options.children) == len(threads))
        options.index = stub_index
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        thread_id = stub.id
        await wait_for(
            pilot,
            lambda: ctx.service.get_thread(thread_id).stage == "published"
            and len(ctx.service.list_posts(thread_id)) == 3
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(thread_screen.query_one("#posts").children) == 3)
        posts = ctx.service.list_posts(thread_id)
        assert posts[0].body == "这是被点开之后生成的一楼正文。"
        assert ctx.service.get_thread(thread_id).initial_generated == 1

        await pilot.press("p")
        await wait_for(pilot, lambda: isinstance(app.screen, PeoplePickerScreen))
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, PersonScreen))
        identity_id = app.screen.identity_id
        assert ctx.service.get_identity(identity_id).kind == "ephemeral"
        await pilot.press("l")
        await wait_for(pilot, lambda: ctx.service.get_identity(identity_id).kind == "resident")
        await pilot.pause()
        identity = ctx.service.get_identity(identity_id)
        assert identity.has_profile and identity.state == "active"
        assert identity.code in {post.author_code for post in posts}

        await pilot.press("e")
        await wait_for(pilot, lambda: isinstance(app.screen, EditProfileScreen))
        edit = app.screen
        edit.query_one("#bio", TextArea).text = "喜欢研究界面为什么让人安心。"
        edit.query_one("#traits", Input).value = "冷静，爱追问"
        edit.query_one("#voice", Input).value = "短句，喜欢反问"
        edit.query_one("#interests", Input).value = "终端，排版"
        edit.query_one("#memory", TextArea).text = "记得那串里提到过界面气质。"
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, PersonScreen))
        await pilot.pause()
        identity = ctx.service.get_identity(identity_id)
        assert identity.bio == "喜欢研究界面为什么让人安心。"
        assert identity.traits == ["冷静", "爱追问"]
        assert identity.interests == ["终端", "排版"]
        assert identity.memory_md == "记得那串里提到过界面气质。"
        assert len(ctx.service.list_residents()) == 1
        # The profile page is still open and now has a resident header.
        assert "常驻岛民" in str(app.screen.query_one("#person-head").render())
