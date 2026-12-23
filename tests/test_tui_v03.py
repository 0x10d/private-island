from __future__ import annotations

from textual.widgets import Input, ListView, OptionList, TextArea

from conftest import SmartFakeLLM
from island.config import MemorySecretStore
from island.generation import drain_jobs
from island.tui.app import IslandApp
from island.tui.management import (
    ActionMenuScreen,
    ConfirmScreen,
    EditPostScreen,
    EditStyleScreen,
    MergeBoardsScreen,
    StyleManagerScreen,
    ThreadStyleScreen,
)
from island.tui.modals import ReplyScreen
from island.tui.screens import BoardScreen, BoardsScreen, PostCard, ThreadCard, ThreadScreen
from test_tui import make_ctx, option_texts, wait_for


async def choose_action(pilot, app, action_id: str) -> None:
    await wait_for(pilot, lambda: isinstance(app.screen, ActionMenuScreen))
    option_list = app.screen.query_one("#action-list", OptionList)
    index = option_list.get_option_index(action_id)
    assert index >= 0, f"action {action_id} not found"
    option_list.highlighted = index
    await pilot.pause()
    await pilot.press("enter")


async def test_board_thread_cards_floor_reply_edit_and_delete_through_tui(tmp_path):
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: SmartFakeLLM())
    thread_id = ctx.service.create_thread(
        "brd_general", "我的测试串", "这是我的第一段正文，用来测试列表里的概览。"
    )
    ctx.service.ensure_open(thread_id)
    drain_jobs(ctx.service, SmartFakeLLM())
    initial_posts = ctx.service.list_posts(thread_id)
    assert [post.no for post in initial_posts] == [1, 2, 3]
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 50)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        threads_view = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(threads_view.children) == 1)
        card = threads_view.children[0]
        assert isinstance(card, ThreadCard)
        assert "我的测试串" in str(card.query_one(".thread-title").render())
        preview = str(card.query_one(".thread-preview").render())
        assert "一楼" in preview and "这是我的第一段正文" in preview
        await wait_for(pilot, lambda: app.focused is threads_view)
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        thread_screen = app.screen
        posts_view = thread_screen.query_one("#posts", ListView)
        await wait_for(pilot, lambda: len(posts_view.children) == 3)
        await wait_for(pilot, lambda: app.focused is posts_view)
        assert posts_view.index == 0
        await pilot.press("down")
        await pilot.pause()
        assert posts_view.index == 1  # arrow keys now move the selected floor

        # r now replies to the selected floor, not just to the thread in general.
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, ReplyScreen))
        reply_screen = app.screen
        assert reply_screen.reply_to_no == 2
        assert "No.2" in str(reply_screen.query_one(".dialog-title").render())
        reply_screen.query_one("#body", TextArea).text = "我回复 No.2"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        await wait_for(
            pilot,
            lambda: len(ctx.service.list_posts(thread_id)) == 6
            and not any(job.status in ("queued", "running") for job in ctx.service.jobs_for_target(thread_id)),
        )
        await wait_for(pilot, lambda: len(posts_view.children) == 6)
        my_reply = next(
            post for post in ctx.service.list_posts(thread_id) if post.author_kind == "owner" and post.no > 1
        )
        assert my_reply.reply_to_no == 2 and my_reply.body == "我回复 No.2"
        posts = ctx.service.list_posts(thread_id)
        ai_post = posts[1]  # No.2, the selected AI reply
        assert ai_post.author_kind != "owner"

        # Select No.2 again (it was preserved as the selected item).
        await wait_for(pilot, lambda: app.focused is posts_view)
        assert posts_view.highlighted_child.post.id == ai_post.id
        await pilot.press("o")
        await choose_action(pilot, app, "edit")
        await wait_for(pilot, lambda: isinstance(app.screen, EditPostScreen))
        app.screen.query_one("#edit_post_body", TextArea).text = "我把这条 AI 发言改得更自然了。"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        await wait_for(pilot, lambda: ctx.service.get_post(ai_post.id).body == "我把这条 AI 发言改得更自然了。")
        await wait_for(pilot, lambda: len(posts_view.children) == 6)
        edited_card = next(
            child for child in posts_view.children if isinstance(child, PostCard) and child.post.id == ai_post.id
        )
        assert "我把这条 AI 发言改得更自然了" in str(edited_card.query_one(".post-body").render())
        assert ctx.service.get_post(ai_post.id).edited_at is not None

        # Delete the same AI post through the action menu and confirm dialog.
        await wait_for(pilot, lambda: app.focused is posts_view)
        await pilot.press("o")
        await choose_action(pilot, app, "delete_post")
        await wait_for(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.pause(0.15)
        await pilot.click("#confirm")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        await wait_for(pilot, lambda: ai_post.id not in {post.id for post in ctx.service.list_posts(thread_id)})
        await wait_for(pilot, lambda: len(posts_view.children) == 5)
        assert [post.no for post in ctx.service.list_posts(thread_id)] == [1, 3, 4, 5, 6]


async def test_board_delete_and_merge_through_the_action_menu(tmp_path):
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: SmartFakeLLM())
    doomed = ctx.service.create_board("待删除版", "一个用来测试删除的版块")
    ctx.service.create_thread(doomed.id, "将要隐藏的串", "正文")
    own_general = ctx.service.create_thread("brd_general", "留在合并版的综合串", "正文")
    own_literature = ctx.service.create_thread("brd_literature", "留在合并版的文学串", "正文")
    ctx.service.enqueue_stub_ideas("brd_general", 1)
    drain_jobs(ctx.service, SmartFakeLLM())
    stub_ids = {thread.id for thread in ctx.service.list_threads("brd_general") if thread.is_stub}
    assert stub_ids
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 50)) as pilot:
        await pilot.pause()
        board_list = app.screen.query_one("#board-list", OptionList)

        # --- Delete a board via o -> 删除 -> 确认
        texts = option_texts(board_list)
        board_list.highlighted = next(i for i, text in enumerate(texts) if "待删除版" in text)
        await pilot.pause()
        await pilot.press("o")
        await choose_action(pilot, app, "delete")
        await wait_for(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.pause(0.15)
        await pilot.click("#confirm")
        await wait_for(pilot, lambda: doomed.id not in {board.id for board in ctx.service.list_boards()})
        await wait_for(pilot, lambda: not any("待删除版" in text for text in option_texts(board_list)))

        # --- Merge general + literature via o -> merge -> pick board -> choose -> confirm
        texts = option_texts(board_list)
        board_list.highlighted = next(i for i, text in enumerate(texts) if "综合" in text)
        await pilot.pause()
        await pilot.press("o")
        await choose_action(pilot, app, "merge")
        await choose_action(pilot, app, "brd_literature")
        await wait_for(pilot, lambda: isinstance(app.screen, MergeBoardsScreen))
        merge = app.screen
        assert merge._selected == {own_general, own_literature}
        assert ctx.service.get_thread(own_general).owner_involved
        assert stub_ids.isdisjoint(merge._selected)
        await pilot.pause()
        merge_options = merge.query_one("#merge-list", OptionList)
        assert merge_options.option_count == 4
        merge.query_one("#merge_name", Input).value = "TUI合并版"
        merge.query_one("#merge_brief", TextArea).text = "从界面合并出来的版块"
        await pilot.pause(0.15)
        await pilot.click("#merge_confirm")
        await wait_for(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.pause(0.15)
        await pilot.click("#confirm")
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, BoardScreen)
            and _safe_board_name(ctx, app.screen.board_id) == "TUI合并版",
        )
        merged = next(board for board in ctx.service.list_boards() if board.name == "TUI合并版")
        assert merged.id not in {"brd_general", "brd_literature"}
        assert {thread.id for thread in ctx.service.list_threads(merged.id)} == {
            own_general,
            own_literature,
        }
        for stub_id in stub_ids:
            assert stub_id not in {thread.id for thread in ctx.service.list_threads(merged.id)}
        assert "TUI合并版" in str(app.screen.query_one("#board-head").render())


async def test_thread_style_and_style_manager_through_tui(tmp_path):
    ctx = make_ctx(tmp_path, MemorySecretStore("sk-test"), client_factory=lambda s, k: SmartFakeLLM())
    thread_id = ctx.service.create_thread("brd_general", "文风测试串", "正文")
    app = IslandApp(ctx)
    async with app.run_test(size=(130, 50)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        threads_view = app.screen.query_one("#thread-list", ListView)
        await wait_for(pilot, lambda: len(threads_view.children) == 1)
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        await pilot.press("w")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadStyleScreen))
        style_screen = app.screen
        style_list = style_screen.query_one("#thread-style-list", OptionList)
        index = style_list.get_option_index("sty_terse")
        style_list.highlighted = index
        style_screen.query_one("#thread_style_prompt", TextArea).text = "不要用比喻，别用感叹号。"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, ThreadScreen))
        saved = ctx.service.get_thread(thread_id)
        assert saved.style_id == "sty_terse"
        assert saved.style_prompt == "不要用比喻，别用感叹号。"

        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardScreen))
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(app.screen, BoardsScreen))
        await pilot.press("y")
        await wait_for(pilot, lambda: isinstance(app.screen, StyleManagerScreen))
        manager_list = app.screen.query_one("#style-list", OptionList)
        assert manager_list.option_count >= 4
        await pilot.pause()
        await pilot.press("n")
        await wait_for(pilot, lambda: isinstance(app.screen, EditStyleScreen))
        app.screen.query_one("#style_name", Input).value = "测试文风"
        app.screen.query_one("#style_instructions", TextArea).text = "只说短句，不要用任何比喻和排比。"
        await pilot.pause(0.15)
        await pilot.click("#save")
        await wait_for(pilot, lambda: isinstance(app.screen, StyleManagerScreen))
        await wait_for(pilot, lambda: any(style.name == "测试文风" for style in ctx.service.list_styles()))
        await wait_for(pilot, lambda: any("测试文风" in text for text in option_texts(manager_list)))


def _safe_board_name(ctx, board_id: str) -> str:
    try:
        return ctx.service.get_board(board_id).name
    except Exception:  # noqa: BLE001
        return ""
