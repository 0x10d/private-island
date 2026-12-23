from __future__ import annotations

from textual.widgets import Input, ListView, OptionList, Switch, TextArea

from conftest import SmartFakeLLM
from island.config import MemorySecretStore
from island.tui.app import IslandApp
from island.tui.modals import (
    ActivitySettingsScreen,
    BoardSettingsScreen,
    EditMeScreen,
    FeedsScreen,
)
from island.tui.screens import BoardScreen, BoardsScreen, MeScreen, ThreadScreen
from test_tui import make_ctx, option_texts, wait_for


def _rss_xml(count: int = 4) -> bytes:
    items = "".join(
        f"<item><title>订阅新闻 {i}</title><link>https://example.test/rss/{i}</link>"
        f"<guid>tui-guid-{i}</guid><description><![CDATA[<p>订阅正文 {i}</p>]]></description></item>"
        for i in range(1, count + 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        "<title>测试订阅源</title><link>https://example.test/</link>"
        f"<description>desc</description>{items}</channel></rss>"
    ).encode("utf-8")


async def test_me_history_profile_and_settings_screens_through_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    thread_id = ctx.service.create_thread("brd_general", "种子串", "种子正文")
    ctx.service.add_owner_reply(thread_id, "我的一条回复")
    ctx.service.record_visit(thread_id)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 48)) as pilot:
        await pilot.pause()
        await pilot.press("m")
        await wait_for(pilot, lambda: isinstance(app.screen, MeScreen))
        await pilot.pause()
        me = app.screen
        head = str(me.query_one("#me-head").render())
        assert "我" in head and "发串 1" in head and "回复 1" in head and "逛过 1 个串" in head
        assert "种子串" in option_texts(me.query_one("#me-list", OptionList))[0]

        await pilot.press("2")
        await wait_for(pilot, lambda: me.mode == "replies")
        await wait_for(pilot, lambda: any("我的一条回复" in text for text in option_texts(me.query_one("#me-list", OptionList))))
        await pilot.press("3")
        await wait_for(pilot, lambda: me.mode == "history")
        await wait_for(pilot, lambda: any("种子串" in text and "逛过 1 次" in text for text in option_texts(me.query_one("#me-list", OptionList))))

        await pilot.press("e")
        await wait_for(pilot, lambda: isinstance(app.screen, EditMeScreen))
        app.screen.query_one("#owner_bio", TextArea).text = "这是一个测试简介。"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, MeScreen))
        await wait_for(pilot, lambda: ctx.settings().owner_bio == "这是一个测试简介。")
        await wait_for(pilot, lambda: "这是一个测试简介。" in str(me.query_one("#me-head").render()))
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardsScreen))

        await pilot.press("t")
        await wait_for(pilot, lambda: isinstance(app.screen, ActivitySettingsScreen))
        modal = app.screen
        modal.query_one("#avg_minutes", Input).value = "12.5"
        modal.query_one("#auto_reply", Switch).value = False
        modal.query_one("#stub_target", Input).value = "4"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardsScreen))
        saved = ctx.settings()
        assert saved.auto_reply_avg_minutes == 12.5
        assert saved.auto_reply_enabled is False
        assert saved.stub_target == 4

        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        await pilot.press("e")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardSettingsScreen))
        settings_screen = app.screen
        settings_screen.query_one("#system_prompt", TextArea).text = "我手写的版块设定：只聊具体的终端工具和界面细节。"
        settings_screen.query_one("#board_brief", TextArea).text = "新的版块简介"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        board = ctx.service.get_board("brd_general")
        assert board.prompt_source == "manual"
        assert board.system_prompt.startswith("我手写")
        assert board.brief == "新的版块简介"
        await wait_for(pilot, lambda: "新的版块简介" in str(app.screen.query_one("#board-head").render()))


async def test_rss_feed_modal_and_news_comments_through_tui(tmp_path, monkeypatch):
    xml = _rss_xml(4)
    fetched: list[str] = []

    def fake_fetch(url: str, **kwargs) -> bytes:
        fetched.append(url)
        return xml

    monkeypatch.setattr("island.rss.fetch_feed_bytes", fake_fetch)
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 48)) as pilot:
        await pilot.pause()
        boards = app.screen.query_one("#board-list", OptionList)
        texts = option_texts(boards)
        news_index = next(i for i, text in enumerate(texts) if "新闻" in text)
        boards.highlighted = news_index
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        assert app.screen.board_id == "brd_news"

        await pilot.press("f")
        await wait_for(pilot, lambda: isinstance(app.screen, FeedsScreen))
        feeds_screen = app.screen
        feed_url = "https://example.test/rss.xml"
        feeds_screen.query_one("#feed_url", Input).value = feed_url
        await pilot.pause(0.15)
        await pilot.click("#add_feed")
        await wait_for(pilot, lambda: len(ctx.service.list_feeds("brd_news")) == 1)
        await wait_for(pilot, lambda: len(ctx.service.list_threads("brd_news")) == 3)
        await wait_for(pilot, lambda: any("测试订阅源" in text for text in option_texts(feeds_screen.query_one("#feed-list", OptionList))))
        assert fetched == [feed_url]

        await pilot.pause(0.15)
        await pilot.click("#close_feeds")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        threads_list = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(threads_list.children) == 3)
        threads = ctx.service.list_threads("brd_news")
        target_index = next(i for i, thread in enumerate(threads) if thread.title == "订阅新闻 1")
        threads_list.index = target_index
        await pilot.pause()
        await pilot.press("enter")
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
        assert posts[0].origin == "rss"
        assert "订阅正文" in posts[0].body
        assert [post.no for post in posts] == [1, 2, 3]
        assert all(post.author_kind == "ephemeral" for post in posts[1:])
        assert len(fake.calls) == 1  # only the RSS article's first comments were generated
        assert ctx.service.get_thread(thread_id).origin == "rss"
