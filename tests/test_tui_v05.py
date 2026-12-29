from __future__ import annotations

import json

from textual.widgets import Input, ListView, OptionList, TextArea

from conftest import SmartFakeLLM
from island.config import MemorySecretStore
from island.generation import drain_jobs
from island.tui.app import IslandApp
from island.tui.management import SummonScreen
from island.tui.modals import NewThreadScreen, ReplyScreen
from island.tui.screens import ReportsScreen, ThreadScreen
from test_tui import make_ctx, wait_for


async def test_direct_speak_speaker_continue_and_summon_count_through_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    thread_id = ctx.service.create_thread("brd_general", "手机化的键盘操作", "这是一楼正文。")
    ctx.service.ensure_open(thread_id)
    drain_jobs(ctx.service, SmartFakeLLM())
    assert len(ctx.service.list_posts(thread_id)) == 3
    original_cast = {member.code: member for member in ctx.service.list_thread_cast(thread_id)}
    assert len(original_cast) == 2

    app = IslandApp(ctx)
    async with app.run_test(size=(130, 52)) as pilot:
        await pilot.pause()
        app.push_screen(ThreadScreen(thread_id))
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen) and app.screen.thread_id == thread_id)
        screen = app.screen
        posts_view = screen.query_one("#posts", ListView)
        await wait_for(pilot, lambda: len(posts_view.children) == 3)
        head = str(screen.query_one("#thread-head").render())
        assert "本串岛民：" in head

        # a = direct new floor; no reply target is attached.
        await pilot.press("a")
        await wait_for(pilot, lambda: isinstance(app.screen, ReplyScreen))
        modal = app.screen
        assert modal.reply_to_no is None
        assert "直接发言" in str(modal.query_one(".dialog-title").render())
        modal.query_one("#body", TextArea).text = "我不引用谁，直接说一楼。"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 6
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(posts_view.children) == 6)
        direct_post = ctx.service.list_posts(thread_id)[3]
        assert direct_post.author_kind == "owner" and direct_post.reply_to_no is None
        # The auto batch contained a remembered cast voice, not only fresh randoms.
        after_my_reply = ctx.service.list_posts(thread_id)[4:]
        assert any(post.author_code in original_cast for post in after_my_reply)

        # c = let the selected islander continue their own No.2 post.
        posts_view.index = 1
        await pilot.pause()
        await pilot.press("c")
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 7
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        continued = ctx.service.list_posts(thread_id)[-1]
        assert continued.author_code == ctx.service.list_posts(thread_id)[1].author_code
        assert continued.reply_to_no == 2 and "我又接着上一条" in continued.body

        # g opens a count chooser; the number is stored in the queued job.
        await pilot.press("g")
        await wait_for(pilot, lambda: isinstance(app.screen, SummonScreen))
        summon = app.screen
        summon.query_one("#summon-count", Input).value = "4"
        await pilot.click("#confirm")
        await wait_for(
            pilot,
            lambda: any(job.kind == "manual_summon" for job in ctx.service.jobs_for_target(thread_id))
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        manual_jobs = [job for job in ctx.service.jobs_for_target(thread_id) if job.kind == "manual_summon"]
        assert manual_jobs and json.loads(manual_jobs[0].payload_json)["count"] == 4
        assert "希望摇来 3–5 位岛民" in str(fake.calls[-1][-1]["content"])
        await wait_for(pilot, lambda: len(posts_view.children) == 9)


async def test_draft_continue_buttons_in_both_compose_screens(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    thread_id = ctx.service.create_thread("brd_general", "输入框续写测试", "楼主已经写的一楼。")
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 52)) as pilot:
        await pilot.pause()
        app.push_screen(NewThreadScreen("brd_general"))
        await wait_for(pilot, lambda: isinstance(app.screen, NewThreadScreen))
        modal = app.screen
        area = modal.query_one("#body", TextArea)
        area.text = "我想先记录一个还没写完的想法"
        await pilot.pause(0.1)
        await pilot.click("#continue_draft")
        await wait_for(pilot, lambda: "接着刚才写到的地方" in area.text)
        assert area.text.startswith("我想先记录一个还没写完的想法")
        assert "接着刚才写到的地方" in area.text
        assert len(ctx.service.list_threads("brd_general")) == 1  # draft was not posted
        assert "kind 是 \"draft_continue\"" in str(fake.calls[-1][-1]["content"])
        await pilot.press("escape")
        await wait_for(pilot, lambda: app.screen is not modal)

        app.push_screen(ReplyScreen(thread_id, "输入框续写测试", reply_to_no=None))
        await wait_for(pilot, lambda: isinstance(app.screen, ReplyScreen))
        modal = app.screen
        area = modal.query_one("#body", TextArea)
        area.text = "我接着楼里的话题说"
        await pilot.pause(0.1)
        await pilot.click("#continue_draft")
        await wait_for(pilot, lambda: "接着刚才写到的地方" in area.text)
        assert area.text.startswith("我接着楼里的话题说")
        prompt = str(fake.calls[-1][-1]["content"])
        assert "输入框续写测试" in prompt and "楼主已经写的一楼" in prompt
        assert len(ctx.service.list_posts(thread_id)) == 1  # still not sent


async def test_report_reference_opens_the_exact_report_in_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(
        tmp_path,
        MemorySecretStore("sk-test"),
        client_factory=lambda s, k: fake,
        auto_reply_enabled=False,
    )
    first = ctx.service.create_thread("brd_general", "周报引用源串", "第一串的一楼。")
    ctx.service.add_owner_reply(first, "第一串的补充。")
    second = ctx.service.create_thread("brd_music", "周报音乐串", "第二串的一楼。")
    ctx.service.request_weekly_report(None)
    drain_jobs(ctx.service, fake)
    report = ctx.service.list_reports()[0]
    assert report.code.startswith("W") and len(report.code) == 8

    app = IslandApp(ctx)
    async with app.run_test(size=(130, 52)) as pilot:
        await pilot.pause()
        app.push_screen(ThreadScreen(first))
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        await pilot.pause(0.2)
        thread_screen.action_open_reference(report.code)
        await wait_for(pilot, lambda: isinstance(app.screen, ReportsScreen))
        reports = app.screen
        report_list = reports.query_one("#report-list", OptionList)
        await wait_for(pilot, lambda: report_list.highlighted_option and report_list.highlighted_option.id == report.id)
        rendered = str(reports.query_one("#report-text").render())
        assert report.code in rendered
        assert report.title in rendered
        # The first report item also exposes its code.
        item_text = str(report_list.get_option_at_index(0).prompt)
        assert report.code in item_text
