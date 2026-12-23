from __future__ import annotations

import base64
import re

from textual.widgets import Input, ListView, OptionList, TextArea

from conftest import SmartFakeLLM
from island.config import MemorySecretStore
from island.generation import drain_jobs
from island.tui.app import IslandApp
from island.tui.modals import ReplyScreen
from island.tui.screens import BoardScreen, BoardsScreen, PostCard, ReportsScreen, ThreadCard, ThreadScreen
from test_tui import make_ctx, option_texts, wait_for


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z3i0AAAAASUVORK5CYII="
)


async def test_op_continue_and_reference_jump_through_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    other_id = ctx.service.create_thread("brd_music", "跨区音乐串", "音乐一楼")
    ctx.service.add_owner_reply(other_id, "音乐二楼")
    other = ctx.service.get_thread(other_id)

    ctx.service.enqueue_stub_ideas("brd_creation", 1)
    drain_jobs(ctx.service, SmartFakeLLM())
    stub = next(thread for thread in ctx.service.list_threads("brd_creation") if thread.is_stub)
    ctx.service.ensure_open(stub.id)
    drain_jobs(ctx.service, SmartFakeLLM())
    original = ctx.service.get_thread(stub.id)
    op_id, op_code = original.author_id, original.author_code
    owner_post_no = ctx.service.add_owner_reply(
        stub.id, f">>{other.code}/No.2 这个音乐串也值得看。", auto_generate=False
    )
    assert len(ctx.service.list_posts(stub.id)) == 4

    app = IslandApp(ctx)
    async with app.run_test(size=(130, 50)) as pilot:
        await pilot.pause()
        board_list = app.screen.query_one("#board-list", OptionList)
        texts = option_texts(board_list)
        board_list.highlighted = next(i for i, text in enumerate(texts) if "创作" in text)
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        threads_view = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(threads_view.children) == 2)
        first_index = next(
            i for i, card in enumerate(threads_view.children) if isinstance(card, ThreadCard) and card.thread.id == stub.id
        )
        threads_view.index = first_index
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        posts_view = thread_screen.query_one("#posts", ListView)
        await wait_for(pilot, lambda: len(posts_view.children) == 4)
        await wait_for(pilot, lambda: app.focused is posts_view)
        # Thread header shows the public thread code and OP badge.
        head_text = str(thread_screen.query_one("#thread-head").render())
        assert original.code in head_text
        first_card = posts_view.children[0]
        assert isinstance(first_card, PostCard) and first_card.is_op

        # 'l' lets the same OP identity write another installment.
        await pilot.press("l")
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(stub.id)) == 5
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(stub.id)),
        )
        await wait_for(pilot, lambda: len(posts_view.children) == 5)
        posts = ctx.service.list_posts(stub.id)
        assert posts[-1].author_id == op_id and posts[-1].author_code == op_code
        assert "楼主接着" in posts[-1].body
        await wait_for(pilot, lambda: "临时身份" in str(thread_screen.query_one("#thread-head").render()))
        assert "临时身份" in str(thread_screen.query_one("#thread-head").render())

        # A real mouse click on the highlighted >>CODE/No.N spans jumps to the other thread.
        owner_post = next(post for post in ctx.service.list_posts(stub.id) if post.no == owner_post_no)
        owner_card = next(
            card for card in posts_view.children if isinstance(card, PostCard) and card.post.id == owner_post.id
        )
        body_widget = owner_card.query_one(".post-body")
        await pilot.click(body_widget, offset=(1, 0))
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, ThreadScreen) and app.screen.thread_id == other_id,
        )
        other_screen = app.screen
        other_view = other_screen.query_one("#posts", ListView)
        await wait_for(pilot, lambda: len(other_view.children) >= 2)
        await wait_for(
            pilot,
            lambda: other_view.highlighted_child is not None
            and isinstance(other_view.highlighted_child, PostCard)
            and other_view.highlighted_child.post.no == 2,
        )
        # >>No.N inside the same thread selects that floor without pushing a screen.
        other_screen.action_open_reference("No.1")
        await wait_for(pilot, lambda: other_view.index == 0)


async def test_send_image_through_reply_modal_and_ai_receives_it(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    thread_id = ctx.service.create_thread("brd_general", "图片功能测试", "先发一条文字帖。")
    image_path = tmp_path / "picture.png"
    image_path.write_bytes(TINY_PNG)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 55)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        threads_view = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(threads_view.children) == 1)
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        posts_view = thread_screen.query_one("#posts", ListView)
        await wait_for(pilot, lambda: len(posts_view.children) >= 1)
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 3
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(posts_view.children) == 3)
        await wait_for(pilot, lambda: app.focused is posts_view)
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, ReplyScreen))
        modal = app.screen
        modal.query_one("#body", TextArea).text = "请看这张图，说说你看到了什么。"
        modal.query_one("#image_path", Input).value = str(image_path)
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 6
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(posts_view.children) == 6)
        my_post = next(
            post for post in ctx.service.list_posts(thread_id) if post.author_kind == "owner" and post.no > 1
        )
        assert len(my_post.images) == 1 and my_post.images[0].filename == "picture.png"
        my_card = next(
            card for card in posts_view.children if isinstance(card, PostCard) and card.post.id == my_post.id
        )
        image_label = str(my_card.query_one(".post-image").render())
        assert "picture.png" in image_label
        assert any(
            isinstance(call[-1]["content"], list)
            and any(
                isinstance(part, dict) and part.get("type") == "image_url"
                for part in call[-1]["content"]
            )
            for call in fake.calls
        )


async def test_weekly_report_can_be_generated_on_demand_through_tui(tmp_path):
    fake = SmartFakeLLM()
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: fake)
    first = ctx.service.create_thread("brd_general", "周报测试串", "这周的一个想法。")
    second = ctx.service.create_thread("brd_music", "周报音乐串", "循环了一周的歌。")
    t1 = ctx.service.get_thread(first)
    t2 = ctx.service.get_thread(second)
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 55)) as pilot:
        await pilot.pause()
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, ReportsScreen))
        report_screen = app.screen
        await wait_for(pilot, lambda: "周报 · 全岛" in str(report_screen.query_one("#report-head").render()))
        await pilot.press("g")
        await wait_for(pilot, lambda: len(ctx.service.list_reports()) == 1)
        await wait_for(
            pilot,
            lambda: not any(
                job.status in ("queued", "running")
                for job in ctx.service.jobs_for_target("global")
                if job.kind == "weekly_report"
            ),
        )
        report_list = report_screen.query_one("#report-list", OptionList)
        await wait_for(pilot, lambda: report_list.option_count == 1)
        await wait_for(
            pilot,
            lambda: "测试周报 · 本周回声" in str(report_screen.query_one("#report-text").render()),
        )
        report = ctx.service.list_reports()[0]
        assert report.scope_name == "全岛" and report.body
        code = re.search(r">>([A-Z0-9]{8})", report.body).group(1)
        target = ctx.service.get_thread_by_code(code)
        assert target.id in {first, second}

        # A report citation behaves like a clickable internal link.
        report_screen.action_open_reference(code)
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, ThreadScreen) and app.screen.thread_id == target.id,
        )

    # Board-scoped reports can be opened from a board with the same r key.
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 55)) as pilot:
        await pilot.pause()
        board_list = app.screen.query_one("#board-list", OptionList)
        board_list.highlighted = next(
            i
            for i in range(board_list.option_count)
            if board_list.get_option_at_index(i).id == "brd_music"
        )
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, ReportsScreen))
        await wait_for(
            pilot,
            lambda: "周报 · 音乐" in str(app.screen.query_one("#report-head").render()),
        )
