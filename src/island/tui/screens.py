from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, cast

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, ListItem, ListView, OptionList, Static
from textual.widgets.option_list import Option

from ..activity import sample_delay_seconds
from ..models import Identity, PostView, Report, ThreadSummary
from ..service import OWNER_ID, ServiceError
from ..util import format_time
from .modals import (
    ActivitySettingsScreen,
    BoardSettingsScreen,
    EditMeScreen,
    EditProfileScreen,
    FeedsScreen,
    NewBoardScreen,
    NewThreadScreen,
    PeoplePickerScreen,
    ReplyScreen,
)
from .management import (
    ActionMenuScreen,
    ConfirmScreen,
    EditPostScreen,
    MergeBoardsScreen,
    StyleManagerScreen,
    SummonScreen,
    ThreadStyleScreen,
)

if TYPE_CHECKING:
    from .app import IslandApp


def _app(screen: Screen) -> "IslandApp":
    return cast("IslandApp", screen.app)


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


REF_PATTERN = re.compile(r">>(?:([A-Z0-9]{8})(?:/No\.(\d+))?|No\.(\d+))")


def render_body_text(body: str) -> Text:
    """Post/report body with highlighted, mouse-clickable >> references."""
    result = Text()
    last = 0
    for match in REF_PATTERN.finditer(body or ""):
        if match.start() > last:
            result.append(body[last : match.start()], style="#d7e1eb")
        token = match.group(0)[2:]
        local = match.group(3) is not None
        style = Style(
            color="#ffd166" if local else "#7dd3fc",
            bold=True,
            underline=True,
            bgcolor="#332b1c" if local else "#173247",
            meta={"@click": f"screen.open_reference({token!r})"},
        )
        result.append(match.group(0), style=style)
        last = match.end()
    if last < len(body or ""):
        result.append((body or "")[last:], style="#d7e1eb")
    return result


def navigate_reference(screen: "Screen", reference: str) -> None:
    """Jump to a thread, or select a floor. Shared by thread/report screens."""
    reference = (reference or "").strip()
    app = _app(screen)
    ctx = app.ctx
    local = re.fullmatch(r"No\.(\d+)", reference)
    if local:
        thread_id = getattr(screen, "thread_id", None)
        if thread_id is None:
            app.notify("这是串内楼层的引用；到串里再点它。", timeout=3)
            return
        screen._select_floor(int(local.group(1)))
        return
    match = re.fullmatch(r"([A-Z0-9]{8})(?:/No\.(\d+))?", reference)
    if match is None:
        app.notify("这个引用格式不对。", timeout=3)
        return
    code = match.group(1)
    no = int(match.group(2)) if match.group(2) else None
    try:
        target = ctx.service.get_thread_by_code(code)
    except ServiceError:
        try:
            report = ctx.service.get_report_by_code(code)
        except ServiceError:
            app.notify(f"找不到串号或周报号 {code}；它可能写错了，或对应的串已经被删除。", severity="warning", timeout=4)
            return
        app.push_screen(ReportsScreen(board_id=None, focus_report_id=report.id))
        return
    current_thread_id = getattr(screen, "thread_id", None)
    if current_thread_id == target.id:
        screen._select_floor(no or 1)
        return
    app.push_screen(ThreadScreen(target.id, focus_post_no=no))


class RefreshableScreen(Screen):
    """Coalesces refresh requests caused by background jobs."""

    def __init__(self) -> None:
        super().__init__()
        self._refreshing = False
        self._again = False

    async def refresh_data(self) -> None:
        if not self.is_mounted:
            return
        if self._refreshing:
            self._again = True
            return
        self._refreshing = True
        try:
            while True:
                self._again = False
                try:
                    await self._load_data()
                except Exception as exc:  # noqa: BLE001 - a broken screen should not kill the TUI
                    self.app.notify(f"刷新失败：{exc}", severity="error", timeout=6)
                if not self._again:
                    break
        finally:
            self._refreshing = False

    async def _load_data(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    async def on_screen_resume(self) -> None:
        await self.refresh_data()


class PostCard(ListItem):
    def __init__(self, post: PostView, *, thread_code: str = "", is_op: bool = False):
        super().__init__(classes="post")
        self.post = post
        self.is_op = is_op
        self.thread_code = thread_code

    def compose(self) -> ComposeResult:
        post = self.post
        meta = Text()
        meta.append(f"No.{post.no}", style="bold #e3ecf5")
        if self.is_op:
            meta.append("  楼主", style="bold #f6c85f")
        meta.append("   ")
        if post.author_kind == "owner":
            meta.append("我", style="bold #ffd166")
        else:
            color = "#7dd3fc" if post.author_kind == "resident" else "#a6b6c9"
            meta.append(post.author_code, style=f"bold {color}")
            if post.author_kind == "resident":
                meta.append("  常驻", style="bold #f6c85f")
        meta.append(f"   {format_time(post.created_at)}", style="#6f8499")
        if post.edited_at is not None:
            meta.append("  已编辑", style="#6f8499")
        if post.stance:
            meta.append(f"   {post.stance}", style="italic #7f93a8")
        if self.thread_code:
            meta.append(f"   {self.thread_code}/No.{post.no}", style="#4f6a82")
        yield Static(meta, classes="post-meta")
        refs: list[str] = []
        if post.reply_to_no is not None:
            refs.append(f"↳ 回复 No.{post.reply_to_no}")
        if post.quotes:
            refs.append("↳ 引用 " + " ".join(f"No.{no}" for no in post.quotes))
        if refs:
            yield Static("   " + "    ".join(refs), classes="post-refs")
        yield Static(render_body_text(post.body), classes="post-body")
        for image in post.images:
            label = Text()
            label.append("图 ", style="bold #7dd3fc")
            label.append(image.filename, style="#bcd8ec")
            label.append(f"  ({max(1, image.size // 1024)} KB)", style="#6f8499")
            yield Static(label, classes="post-image")


class ThreadCard(ListItem):
    """Board thread list entry: title / OP preview / compact meta, same in every board."""

    def __init__(self, thread: ThreadSummary):
        super().__init__(classes="thread-card")
        self.thread = thread

    def compose(self) -> ComposeResult:
        thread = self.thread
        title = Text()
        title.append(thread.title, style="bold #edf4fb")
        if thread.is_stub:
            title.append("   草稿", style="bold #f6c85f")
        yield Static(title, classes="thread-title")
        if thread.is_stub:
            preview = thread.hook or "（空壳草稿，点开后岛民才会写成正文）"
        else:
            preview = thread.op_body or "（一楼没有正文）"
        prefix = "引子  " if thread.is_stub else "一楼  "
        yield Static(prefix + _clip(preview, 110), classes="thread-preview", markup=False)
        meta = Text()
        if thread.is_stub:
            meta.append("尚未成形 · 点开后才生成一楼与回复", style="#8c9fb4")
            if thread.owner_involved:
                meta.append(" · 我参与过", style="#8fb3cc")
        else:
            who = "我" if thread.author_kind == "owner" else (thread.author_code or "？")
            meta.append(f"{who}  ·  {thread.reply_count} 回复  ·  {format_time(thread.last_activity_at)}", style="#8198ad")
            if thread.owner_involved:
                meta.append("  ·  我参与过", style="#8fb3cc")
        if thread.code:
            meta.append(f"  ·  串号 {thread.code}", style="#5f7a92")
        yield Static(meta, classes="thread-meta")


class BoardsScreen(RefreshableScreen):
    BINDINGS = [
        Binding("b", "new_board", "新版块"),
        Binding("o", "more", "操作"),
        Binding("y", "styles", "文风方案"),
        Binding("m", "me", "我的主页"),
        Binding("h", "history", "历史记录"),
        Binding("r", "reports", "周报"),
        Binding("t", "rhythm", "节奏设置"),
        Binding("s", "settings", "API 设置"),
        Binding("q", "quit", "退出"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._prefer_board_id: str | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="boards-head", classes="topbar")
        yield Static(id="boards-status", classes="statusline")
        yield Static(id="boards-guide", classes="guide")
        yield OptionList(id="board-list")
        yield Footer()

    async def on_mount(self) -> None:
        await self.refresh_data()
        self.query_one("#board-list", OptionList).focus()

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        boards = ctx.service.list_boards()
        header = Text()
        header.append("私 人 群 岛", style="bold #f3f8fd")
        header.append("\n一个只属于你的、由 AI 岛民住着的论坛", style="#8ea3b8")
        self.query_one("#boards-head", Static).update(header)
        self.query_one("#boards-status", Static).update(
            Text(f"{ctx.status_line()}    ·    {len(boards)} 个版块", style="#8ea3b8")
        )
        guide = Text()
        guide.append("操作指引  ", style="bold #a9c8e0")
        guide.append("首页: ↑↓选版块 · Enter进入 · o操作(设定/合并/删除) · y文风 · r周报 · b新版块 · m我 · h历史 · t节奏 · s设置 · q退出\n", style="#8ea3b8")
        guide.append("版块: n发串 · i起头 · e设定 · f RSS · t节奏\n", style="#8ea3b8")
        guide.append("串页: ↑↓选楼 · r回选中楼 · a直接发言 · c让TA接着写 · o编辑/删除/留住 · g让岛民写(可选人数) · w文风 · l楼主续写\n", style="#8ea3b8")
        guide.append("菜单/列表使用 ↑↓ + Enter；弹窗 Ctrl+S 保存、Esc 取消。底部始终显示本界面的快捷键提示。", style="#8ea3b8")
        self.query_one("#boards-guide", Static).update(guide)
        option_list = self.query_one("#board-list", OptionList)
        old_id = option_list.highlighted_option.id if option_list.highlighted_option else None
        options: list[Option] = []
        ids: list[str] = []
        for board in boards:
            prompt = Text()
            prompt.append(board.name, style="bold #e8f1fb")
            prompt.append(f"   {_clip(board.brief, 38)}", style="#90a3b7")
            count = f"{board.thread_count} 串"
            if board.stub_count:
                count += f"（{board.stub_count} 草稿）"
            prompt.append(f"   · {count}", style="#637b92")
            options.append(Option(prompt, id=board.id))
            ids.append(board.id)
        option_list.clear_options()
        option_list.add_options(options)
        if ids:
            preferred = self._prefer_board_id
            self._prefer_board_id = None
            if preferred in ids:
                option_list.highlighted = ids.index(preferred)
            else:
                option_list.highlighted = ids.index(old_id) if old_id in ids else 0

    @on(OptionList.OptionSelected, "#board-list")
    def _open_board(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.app.push_screen(BoardScreen(event.option.id))

    def action_new_board(self) -> None:
        self.app.push_screen(NewBoardScreen(), self._after_new_board)

    def _after_new_board(self, board_id: str | None) -> None:
        if board_id:
            self.app.push_screen(BoardScreen(board_id))

    def action_settings(self) -> None:
        self.app.open_settings()

    def _selected_board_id(self) -> str | None:
        option = self.query_one("#board-list", OptionList).highlighted_option
        return option.id if option is not None else None

    def action_more(self) -> None:
        board_id = self._selected_board_id()
        if not board_id:
            return
        ctx = _app(self).ctx
        try:
            board = ctx.service.get_board(board_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=4)
            return
        self.app.push_screen(
            ActionMenuScreen(
                f"版块操作 · {board.name}",
                "对当前选中的版块做什么？合并或删除前都会再确认一次。",
                [
                    ("open", "打开版块"),
                    ("settings", "版块设定（名字 / 简介 / 系统提示词）"),
                    ("merge", "合并到另一个版块…"),
                    ("delete", "删除这个版块…"),
                ],
                destructive={"delete"},
            ),
            lambda action: self._after_board_action(board_id, action),
        )

    def _after_board_action(self, board_id: str, action: str | None) -> None:
        if action == "open":
            self.app.push_screen(BoardScreen(board_id))
        elif action == "settings":
            self.app.push_screen(BoardSettingsScreen(board_id), self._after_board_settings)
        elif action == "merge":
            self._choose_merge_target(board_id)
        elif action == "delete":
            self._confirm_delete_board(board_id)

    def _after_board_settings(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("版块设定已保存。", timeout=2)
            self.app._scheduler_tick()
        asyncio.create_task(self.refresh_data())

    def _choose_merge_target(self, board_id: str) -> None:
        ctx = _app(self).ctx
        others = [board for board in ctx.service.list_boards() if board.id != board_id]
        if not others:
            self.app.notify("没有其他版块可以合并。", timeout=3)
            return
        options = [(board.id, f"{board.name}  ·  {_clip(board.brief, 34)}  ·  {board.thread_count} 串") for board in others]
        self.app.push_screen(
            ActionMenuScreen(
                "选择要合并的另一个版块",
                "两个版块会合并为一个新板块；下一步选择保留哪些串。",
                options,
            ),
            lambda other_id: self._after_merge_target(board_id, other_id),
        )

    def _after_merge_target(self, board_a_id: str, board_b_id: str | None) -> None:
        if board_b_id:
            self.app.push_screen(
                MergeBoardsScreen(board_a_id, board_b_id), self._after_merge
            )

    def _after_merge(self, new_board_id: str | None) -> None:
        if new_board_id:
            self._prefer_board_id = new_board_id
            self.app.notify("版块已合并；保留的串都移到了新板块。", timeout=4)
            self.app._scheduler_tick()
            asyncio.create_task(self.refresh_data())
            self.app.push_screen(BoardScreen(new_board_id))

    def _confirm_delete_board(self, board_id: str) -> None:
        ctx = _app(self).ctx
        try:
            board = ctx.service.get_board(board_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=4)
            return
        message = (
            f"删除版块「{board.name}」？\n"
            f"它会从首页消失，里面的 {board.thread_count} 个串（{board.stub_count} 个草稿）不再出现，"
            "它的 RSS 订阅也会被移除。\n\n"
            "数据库里会保留一份隐藏的副本，但程序没有恢复入口；删除前请确认备份。"
        )
        self.app.push_screen(
            ConfirmScreen("确认删除版块", message, "删除版块", danger=True),
            lambda confirmed: self._delete_board_confirmed(board_id, confirmed),
        )

    def _delete_board_confirmed(self, board_id: str, confirmed: bool | None) -> None:
        if not confirmed:
            return
        try:
            result = _app(self).ctx.service.delete_board(board_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        self.app.notify(f"版块已删除（{result['threads']} 个串随之隐藏）。", timeout=4)
        asyncio.create_task(self.refresh_data())

    def action_styles(self) -> None:
        self.app.push_screen(StyleManagerScreen(), self._after_styles)

    def _after_styles(self, changed: bool | None) -> None:
        asyncio.create_task(self.refresh_data())

    def action_me(self) -> None:
        self.app.push_screen(MeScreen("threads"))

    def action_reports(self) -> None:
        self.app.push_screen(ReportsScreen(None))

    def action_history(self) -> None:
        self.app.push_screen(MeScreen("history"))

    def action_rhythm(self) -> None:
        self.app.push_screen(ActivitySettingsScreen(), self._after_rhythm)

    def _after_rhythm(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("节奏设置已保存。", timeout=2)
            self.app.after_activity_settings()
        asyncio.create_task(self.refresh_data())

    def action_quit(self) -> None:
        self.app.exit()


class BoardScreen(RefreshableScreen):
    BINDINGS = [
        Binding("n", "new_thread", "发新串"),
        Binding("i", "ideas", "岛民起头"),
        Binding("e", "board_settings", "版块设定"),
        Binding("f", "feeds", "订阅源"),
        Binding("t", "rhythm", "节奏设置"),
        Binding("o", "more", "串操作"),
        Binding("r", "reports", "周报"),
        Binding("m", "me", "我的主页"),
        Binding("s", "settings", "API 设置"),
        Binding("escape", "back", "返回", show=False),
        Binding("q", "back", "返回"),
    ]

    def __init__(self, board_id: str):
        super().__init__()
        self.board_id = board_id
        self._list_signature: tuple | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="board-head", classes="topbar")
        yield Static(id="board-status", classes="statusline")
        yield Static(id="thread-empty", classes="empty")
        yield ListView(id="thread-list")
        yield Footer()

    async def on_mount(self) -> None:
        await self.refresh_data()
        self.query_one("#thread-list", ListView).focus()

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        board = ctx.service.get_board(self.board_id)
        threads = ctx.service.list_threads(self.board_id)
        jobs = ctx.service.jobs_for_target(self.board_id)

        head = Text()
        head.append(f"◈ {board.name}", style="bold #f3f8fd")
        head.append("\n" + (board.brief or "（还没有兴趣设定）"), style="#8ea3b8")
        self.query_one("#board-head", Static).update(head)

        status = ctx.status_line()
        prompt_jobs = [job for job in jobs if job.kind == "board_prompt"]
        idea_jobs = [job for job in jobs if job.kind == "stub_ideas"]
        if board.kind == "news":
            status += f"    ·    RSS 源 {len(ctx.service.list_feeds(board.id))} 个（按 f 管理）"
        if any(job.status in ("queued", "running") for job in prompt_jobs):
            status += "    ·    岛民正在写版块设定…"
        elif prompt_jobs and prompt_jobs[0].status == "failed" and not board.system_prompt:
            status += "    ·    版块设定生成失败（按 e 可重写）"
        if any(job.status in ("queued", "running") for job in idea_jobs):
            status += "    ·    岛民正在起头，草稿马上出现…"
        elif idea_jobs and idea_jobs[0].status == "failed":
            status += "    ·    上次起头失败：" + _clip(idea_jobs[0].error or "", 80) + "（再按 i 重试）"
        self.query_one("#board-status", Static).update(Text(status, style="#8ea3b8"))

        signature = tuple(
            (
                thread.id,
                thread.stage,
                thread.reply_count,
                thread.last_activity_at,
                thread.title,
                thread.hook,
                thread.op_body,
                thread.owner_involved,
                thread.author_code,
            )
            for thread in threads
        )
        if signature == self._list_signature:
            return
        self._list_signature = signature
        list_view = self.query_one("#thread-list", ListView)
        old_child = list_view.highlighted_child
        old_id = old_child.thread.id if isinstance(old_child, ThreadCard) else None
        old_index = list_view.index or 0
        await list_view.clear()
        ids = [thread.id for thread in threads]
        if threads:
            await list_view.extend([ThreadCard(thread) for thread in threads])
            list_view.index = ids.index(old_id) if old_id in ids else min(old_index, len(ids) - 1)
            if self.app.screen is self:
                self.call_after_refresh(list_view.focus)
        empty = self.query_one("#thread-empty", Static)
        list_view.display = bool(threads)
        empty.display = not threads
        if not threads:
            if board.kind == "news":
                text = "新闻版还没有内容。按 f 添加 RSS 订阅源；订阅源会以普通帖子的样子出现在这里。"
            else:
                text = "这个版块还没有串。按 n 发第一条，或按 i 让岛民起头；开启节奏设置后岛民也会自动来起头。"
            empty.update(Text(text, style="#8196ab"))

    def _selected_thread(self) -> ThreadSummary | None:
        child = self.query_one("#thread-list", ListView).highlighted_child
        return child.thread if isinstance(child, ThreadCard) else None

    def action_more(self) -> None:
        thread = self._selected_thread()
        if thread is None:
            return
        label = "草稿" if thread.is_stub else f"{thread.reply_count} 回复"
        self.app.push_screen(
            ActionMenuScreen(
                f"串操作 · {_clip(thread.title, 30)}",
                f"{label} · 对当前选中的这一条串做什么？",
                [("open", "打开这个串"), ("delete", "删除这个串…")],
                destructive={"delete"},
            ),
            lambda action: self._after_thread_action(thread, action),
        )

    def _after_thread_action(self, thread: ThreadSummary, action: str | None) -> None:
        if action == "open":
            self.app.push_screen(ThreadScreen(thread.id))
        elif action == "delete":
            self.app.push_screen(
                ConfirmScreen(
                    "确认删除串",
                    f"删除「{_clip(thread.title, 40)}」？\n"
                    f"这个串的 {max(0, thread.post_count)} 条内容会从所有列表和历史里消失"
                    "（数据库里保留隐藏副本，但没有恢复入口）。",
                    "删除这个串",
                    danger=True,
                ),
                lambda confirmed: self._delete_thread_confirmed(thread.id, confirmed),
            )

    def _delete_thread_confirmed(self, thread_id: str, confirmed: bool | None) -> None:
        if not confirmed:
            return
        try:
            _app(self).ctx.service.delete_thread(thread_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        self.app.notify("串已删除。", timeout=3)
        asyncio.create_task(self.refresh_data())

    @on(ListView.Selected, "#thread-list")
    def _open_thread(self, event: ListView.Selected) -> None:
        if isinstance(event.item, ThreadCard):
            self.app.push_screen(ThreadScreen(event.item.thread.id))

    def action_new_thread(self) -> None:
        self.app.push_screen(NewThreadScreen(self.board_id), self._after_new_thread)

    def _after_new_thread(self, thread_id: str | None) -> None:
        if thread_id:
            self.app.push_screen(ThreadScreen(thread_id))

    def action_ideas(self) -> None:
        ctx = _app(self).ctx
        try:
            ctx.service.enqueue_stub_ideas(self.board_id, 2)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify("岛民正在起头，草稿会出现在列表里。", timeout=3)
        else:
            self.app.notify("已记下。设置 API Key 后，岛民会自动开始起头。", severity="warning", timeout=5)
            self.app.open_settings()
        asyncio.create_task(self.refresh_data())

    def action_board_settings(self) -> None:
        self.app.push_screen(BoardSettingsScreen(self.board_id), self._after_board_settings)

    def _after_board_settings(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("版块设定已保存。", timeout=2)
            self.app._scheduler_tick()
        asyncio.create_task(self.refresh_data())

    def action_rhythm(self) -> None:
        self.app.push_screen(ActivitySettingsScreen(), self._after_rhythm)

    def _after_rhythm(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("节奏设置已保存。", timeout=2)
            self.app.after_activity_settings()
        asyncio.create_task(self.refresh_data())

    def action_feeds(self) -> None:
        ctx = _app(self).ctx
        try:
            board = ctx.service.get_board(self.board_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=4)
            return
        if board.kind != "news":
            self.app.notify("订阅源只放在「新闻」版块。按 e 可以修改当前版块的设定。", timeout=4)
            return
        self.app.push_screen(FeedsScreen(self.board_id), self._after_feeds)

    def _after_feeds(self, changed: bool | None) -> None:
        self.app._scheduler_tick()
        asyncio.create_task(self.refresh_data())

    def action_me(self) -> None:
        self.app.push_screen(MeScreen("threads"))

    def action_reports(self) -> None:
        self.app.push_screen(ReportsScreen(self.board_id))

    def action_settings(self) -> None:
        self.app.open_settings()

    def action_back(self) -> None:
        self.app.pop_screen()


class ThreadScreen(RefreshableScreen):
    BINDINGS = [
        Binding("r", "reply", "回复选中楼"),
        Binding("a", "speak", "直接发言"),
        Binding("c", "continue_speaker", "让TA接着写"),
        Binding("o", "more", "更多操作"),
        Binding("w", "style", "本串文风"),
        Binding("l", "op_write", "楼主开始写"),
        Binding("g", "summon", "让岛民写"),
        Binding("t", "retry", "重试"),
        Binding("p", "people", "岛民"),
        Binding("m", "me", "我的主页"),
        Binding("s", "settings", "设置"),
        Binding("escape", "back", "返回", show=False),
        Binding("q", "back", "返回"),
    ]

    def __init__(self, thread_id: str, focus_post_no: int | None = None):
        super().__init__()
        self.thread_id = thread_id
        self._pending_focus_no = focus_post_no
        self._post_ids: list[str] = []
        self._post_signature: tuple = ()
        self._thread: ThreadSummary | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="thread-head", classes="topbar")
        yield Static(id="thread-empty", classes="empty")
        yield ListView(id="posts")
        yield Static(id="gen-status", classes="statusline")
        yield Footer()

    async def on_mount(self) -> None:
        ctx = _app(self).ctx
        try:
            ctx.service.record_visit(self.thread_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=6)
        self._ensure_on_open()
        if ctx.ai_ready():
            self.app.kick_generation()
        await self.refresh_data()

    async def on_screen_resume(self) -> None:
        self._ensure_on_open()
        if _app(self).ctx.ai_ready():
            self.app.kick_generation()
        await super().on_screen_resume()

    def _ensure_on_open(self) -> None:
        """Apply the timing policy when a thread is entered or returned to.

        - an unopened draft is opened immediately (clicking it is the request);
        - an RSS thread's first comments are generated immediately on click;
        - my own thread/reply follows the timed auto-reply setting (or waits
          for manual summon when it is switched off).
        """
        ctx = _app(self).ctx
        try:
            thread = ctx.service.get_thread(self.thread_id)
            if thread.is_stub:
                ctx.service.ensure_open(self.thread_id)
                return
            if int(thread.initial_generated) != 0 or not ctx.ai_ready():
                return
            settings = ctx.settings()
            if thread.origin == "rss":
                delay = 0.0
            elif settings.auto_reply_enabled:
                delay = sample_delay_seconds(settings.auto_reply_avg_minutes)
            else:
                return
            ctx.service.ensure_open(self.thread_id, initial_delay_seconds=delay)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        thread = ctx.service.get_thread(self.thread_id)
        self._thread = thread
        posts = ctx.service.list_posts(self.thread_id)
        cast = ctx.service.list_thread_cast(self.thread_id)
        state = ctx.service.thread_job_state(self.thread_id)
        settings = ctx.settings()

        head = Text()
        head.append(thread.title, style="bold #f3f8fd")
        head.append("\n")
        if thread.is_stub:
            head.append(f"草稿 · 尚未成形 · 串号 {thread.code}", style="bold #f6c85f")
            head.append(f"    {thread.hook}", style="#9fb1c5")
        else:
            author = "我" if thread.author_kind == "owner" else (thread.author_code or "？")
            head.append(
                f"串号 {thread.code}    ·    {thread.board_name}    ·    楼主 {author}    ·    "
                f"{thread.reply_count} 条回复    ·    {format_time(thread.last_activity_at)}",
                style="#8ea3b8",
            )
            if thread.op_persona.strip():
                head.append(
                    f"\n楼主 {author} 的临时身份：{_clip(thread.op_persona, 120)}",
                    style="#a9c4d8",
                )
        if cast:
            head.append(
                "\n本串岛民：" + "、".join(member.code for member in cast),
                style="#7f9db8",
            )
        pending_members = [member for member in cast if member.pending]
        if pending_members:
            head.append(
                "\n待回应：" + "、".join(
                    f"{member.code}（回 No.{member.pending_target_no}）"
                    for member in pending_members
                ),
                style="#d9b45a",
            )
        self.query_one("#thread-head", Static).update(head)

        post_signature = tuple(
            (
                post.id,
                post.no,
                post.body,
                post.edited_at,
                post.reply_to_no,
                tuple(post.quotes),
                post.author_code,
                tuple(image.id for image in post.images),
            )
            for post in posts
        )
        if post_signature != self._post_signature:
            container = self.query_one("#posts", ListView)
            old_child = container.highlighted_child
            old_id = old_child.post.id if isinstance(old_child, PostCard) else None
            old_index = container.index or 0
            await container.clear()
            empty = self.query_one("#thread-empty", Static)
            container.display = bool(posts)
            empty.display = not posts
            if posts:
                await container.extend(
                    [
                        PostCard(post, thread_code=thread.code, is_op=(post.author_id == thread.author_id))
                        for post in posts
                    ]
                )
                if old_id is not None and any(post.id == old_id for post in posts):
                    container.index = next(i for i, post in enumerate(posts) if post.id == old_id)
                else:
                    container.index = min(old_index, len(posts) - 1)
                if self._pending_focus_no is not None:
                    match = next(
                        (i for i, post in enumerate(posts) if post.no == self._pending_focus_no), None
                    )
                    if match is not None:
                        container.index = match
                        self._pending_focus_no = None
                    else:
                        self.app.notify(
                            f"引用的 No.{self._pending_focus_no} 不存在或已经被删除。",
                            severity="warning",
                            timeout=4,
                        )
                        self._pending_focus_no = None
            else:
                if thread.is_stub:
                    draft = Text()
                    draft.append("草稿\n", style="bold #f6c85f")
                    draft.append(thread.hook, style="#c8d5e2")
                    draft.append("\n\n（岛民会把它写成一楼正文，并带来第一批回复。）", style="#788ea4")
                    empty.update(draft)
                else:
                    empty.update(Text("还没有回复。按 g 叫几个岛民来。", style="#8196ab"))
            self._post_ids = [post.id for post in posts]
            self._post_signature = post_signature
            if posts and self.app.screen is self:
                self.call_after_refresh(container.focus)

        if not ctx.ai_ready():
            if state.active:
                status = "尚未设置 API Key。按 s 填好后，岛民就会开始写。"
            else:
                status = "尚未设置 API Key。按 s 设置后可以叫岛民发言。"
            self.query_one("#gen-status", Static).update(Text(status, style="#f6c85f"))
        elif state.running or state.due:
            status = "岛民正在写…"
            if state.waiting:
                status += f"（后面还有 {state.waiting} 批在路上）"
            self.query_one("#gen-status", Static).update(Text(status, style="#7dd3fc"))
        elif state.waiting:
            due = format_time(state.next_due_at)
            status = f"岛民大概会在 {due} 左右来回复（按 g 可以立刻召唤）"
            self.query_one("#gen-status", Static).update(Text(status, style="#8fb3cc"))
        elif state.failed is not None:
            status = "上次生成失败：" + _clip(state.failed.error or "未知错误", 110) + "    按 t 重试"
            self.query_one("#gen-status", Static).update(Text(status, style="#ff8a80"))
        elif not thread.is_stub and not thread.initial_generated and not settings.auto_reply_enabled:
            self.query_one("#gen-status", Static).update(
                Text("自动回复已关闭。按 g 可以立刻叫岛民来。", style="#8ea3b8")
            )
        else:
            self.query_one("#gen-status", Static).update(Text(""))

    def _after_reply_modal(self, saved: bool | None) -> None:
        ctx = _app(self).ctx
        if saved:
            if ctx.ai_ready():
                self.app.kick_generation()
            else:
                self.app.notify("已发送。设置 API Key 后按 g 叫岛民接话。", timeout=4)
            asyncio.create_task(self.refresh_data())

    def _selected_post(self) -> PostView | None:
        child = self.query_one("#posts", ListView).highlighted_child
        return child.post if isinstance(child, PostCard) else None

    def _open_reply_to(self, reply_to_no: int | None) -> None:
        thread = self._thread
        if thread is None or thread.is_stub:
            self.app.notify("草稿还没成形，等它长出来再回复。", severity="warning", timeout=3)
            return
        self.app.push_screen(
            ReplyScreen(self.thread_id, thread.title, reply_to_no=reply_to_no),
            self._after_reply_modal,
        )

    def action_speak(self) -> None:
        """Start a new floor without replying to any particular post."""
        self._open_reply_to(None)

    def action_reply(self) -> None:
        thread = self._thread
        if thread is None or thread.is_stub:
            self.app.notify("草稿还没成形，等它长出来再回复。", severity="warning", timeout=3)
            return
        post = self._selected_post()
        if post is None:
            self.app.notify("这串还没有可以回复的楼。", severity="warning", timeout=3)
            return
        self._open_reply_to(post.no)

    def action_more(self) -> None:
        post = self._selected_post()
        if post is None:
            self.app.notify("先把光标移动到一条发言上。", timeout=2)
            return
        who = "我" if post.author_kind == "owner" else post.author_code
        options: list[tuple[str, str]] = [
            ("reply", f"回复 No.{post.no}"),
            ("op_write", "楼主开始写（同一身份续写）"),
            ("edit", "编辑这条发言…"),
        ]
        if post.author_kind != "owner":
            options.insert(1, ("continue_speaker", f"让 {post.author_code} 接着写这条发言"))
            options.append(("people", "查看这位岛民（可留住）"))
        if post.no == 1:
            options.append(("delete_thread", "删除整个串…"))
        else:
            options.append(("delete_post", "删除这条发言…"))
        self.app.push_screen(
            ActionMenuScreen(
                f"No.{post.no} · {who} · 更多操作",
                "对当前选中的这一楼做什么？删除只会从显示与后续生成里移除，楼号不会重排。",
                options,
                destructive={"delete_post", "delete_thread"},
            ),
            lambda action: self._after_post_action(post, action),
        )

    def _after_post_action(self, post: PostView, action: str | None) -> None:
        if action == "reply":
            self._open_reply_to(post.no)
        elif action == "continue_speaker":
            self._request_speaker_continue(post)
        elif action == "op_write":
            self.action_op_write()
        elif action == "edit":
            self.app.push_screen(EditPostScreen(post), self._after_edit_post)
        elif action == "people":
            self.app.push_screen(PersonScreen(post.author_id))
        elif action == "delete_thread":
            self.app.push_screen(
                ConfirmScreen(
                    "确认删除整个串",
                    f"删除「{_clip(self._thread.title if self._thread else '', 40)}」？\n"
                    f"串里的 {max(0, (self._thread.post_count if self._thread else 0))} 条内容会不再出现在任何列表里"
                    "（数据库里保留隐藏副本，但没有恢复入口）。",
                    "删除整个串",
                    danger=True,
                ),
                self._delete_thread_confirmed,
            )
        elif action == "delete_post":
            self.app.push_screen(
                ConfirmScreen(
                    "确认删除这条发言",
                    f"删除 No.{post.no} 的这条发言？\n它不会再出现在串里，也不会再进入之后给 AI 的上下文；"
                    "其它楼的编号保持不变。",
                    "删除这条发言",
                    danger=True,
                ),
                lambda confirmed: self._delete_post_confirmed(post, confirmed),
            )

    def _after_edit_post(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("发言已修改。", timeout=2)
        asyncio.create_task(self.refresh_data())

    def _delete_post_confirmed(self, post: PostView, confirmed: bool | None) -> None:
        if not confirmed:
            return
        try:
            _app(self).ctx.service.delete_post(post.id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        self.app.notify(f"No.{post.no} 已删除。", timeout=2)
        asyncio.create_task(self.refresh_data())

    def _delete_thread_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        try:
            _app(self).ctx.service.delete_thread(self.thread_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        self.app.notify("整个串已删除。", timeout=3)
        self.app.pop_screen()

    def action_style(self) -> None:
        self.app.push_screen(ThreadStyleScreen(self.thread_id), self._after_style)

    def _after_style(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("本串文风已保存；之后的生成会使用它。", timeout=3)
        asyncio.create_task(self.refresh_data())

    def action_op_write(self) -> None:
        ctx = _app(self).ctx
        try:
            ctx.service.request_op_continue(self.thread_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="warning", timeout=4)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify("楼主正在以同一个身份接着写……", timeout=2)
        else:
            self.app.notify("已记下。按 s 设置 API Key 后，楼主会开始续写。", severity="warning", timeout=5)
            self.app.open_settings()
        asyncio.create_task(self.refresh_data())

    def action_continue_speaker(self) -> None:
        post = self._selected_post()
        if post is None:
            self.app.notify("先把光标移动到一条发言上。", timeout=2)
            return
        self._request_speaker_continue(post)

    def _request_speaker_continue(self, post: PostView) -> None:
        if post.author_kind == "owner":
            self.app.notify("这是你自己的发言。请在自己的发帖输入框里用「接着写」续写草稿。", severity="warning", timeout=5)
            return
        ctx = _app(self).ctx
        try:
            ctx.service.request_speaker_continue(self.thread_id, post.no)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="warning", timeout=4)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify(f"{post.author_code} 正在接着写 No.{post.no}……", timeout=2)
        else:
            self.app.notify("已记下。按 s 设置 API Key 后，岛民会开始续写。", severity="warning", timeout=5)
            self.app.open_settings()
        asyncio.create_task(self.refresh_data())

    def _select_floor(self, no: int) -> None:
        posts = _app(self).ctx.service.list_posts(self.thread_id)
        index = next((i for i, post in enumerate(posts) if post.no == no), None)
        if index is None:
            self.app.notify(f"No.{no} 不存在或已经被删除。", severity="warning", timeout=3)
            return
        view = self.query_one("#posts", ListView)
        if not view.display:
            return
        view.index = index
        view.focus()
        self.app.notify(f"已跳到 No.{no}。", timeout=2)

    def action_open_reference(self, reference: str) -> None:
        navigate_reference(self, reference)

    def action_summon(self) -> None:
        pending = sum(1 for member in _app(self).ctx.service.list_thread_cast(self.thread_id) if member.pending)
        self.app.push_screen(SummonScreen(pending_count=pending), self._after_summon_count)

    def _after_summon_count(self, count: int | None) -> None:
        if count is None:
            return
        ctx = _app(self).ctx
        try:
            ctx.service.request_manual_summon(self.thread_id, count)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="warning", timeout=4)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify(f"已叫来 {count} 位岛民来写……", timeout=2)
        else:
            self.app.notify("已记下。按 s 设置 API Key 后，岛民会自动开始回复。", severity="warning", timeout=5)
        asyncio.create_task(self.refresh_data())

    def action_retry(self) -> None:
        ctx = _app(self).ctx
        state = ctx.service.thread_job_state(self.thread_id)
        if state.active:
            self.app.notify("已经有正在等待或生成的批次了。", timeout=2)
            return
        if state.failed is None:
            self.app.notify("现在没有需要重试的失败任务。", timeout=2)
            return
        job_id = ctx.service.retry_last_failed(self.thread_id)
        if job_id is None:
            self.app.notify("没有可重试的任务。", timeout=2)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify("已重新排队。", timeout=2)
        else:
            self.app.notify("已重新排队。先按 s 设置 API Key 吧。", severity="warning", timeout=4)
            self.app.open_settings()
        asyncio.create_task(self.refresh_data())

    def action_people(self) -> None:
        ctx = _app(self).ctx
        identities = ctx.service.list_identities_in_thread(self.thread_id)
        if not identities:
            self.app.notify("这串里还没有岛民发过言。", timeout=2)
            return
        self.app.push_screen(PeoplePickerScreen(identities), self._after_people_picked)

    def _after_people_picked(self, identity_id: str | None) -> None:
        if identity_id:
            self.app.push_screen(PersonScreen(identity_id))

    def action_settings(self) -> None:
        self.app.open_settings()

    def action_me(self) -> None:
        self.app.push_screen(MeScreen("threads"))

    def action_back(self) -> None:
        self.app.pop_screen()


class PersonScreen(RefreshableScreen):
    BINDINGS = [
        Binding("l", "keep", "留住"),
        Binding("e", "edit", "编辑档案"),
        Binding("s", "settings", "设置"),
        Binding("escape", "back", "返回", show=False),
        Binding("q", "back", "返回"),
    ]

    def __init__(self, identity_id: str):
        super().__init__()
        self.identity_id = identity_id
        self._identity: Identity | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="person-head", classes="topbar")
        yield VerticalScroll(id="person-body")
        yield Footer()

    async def on_mount(self) -> None:
        await self.refresh_data()
        self.query_one("#person-body", VerticalScroll).focus()

    def _section(self, target: Text, title: str, value: str) -> None:
        target.append(title + "\n", style="bold #8fb3cc")
        target.append((value or "（还没写）") + "\n\n", style="#d5e0eb")

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        identity = ctx.service.get_identity(self.identity_id)
        self._identity = identity
        history = ctx.service.get_history(self.identity_id)
        head = Text()
        if identity.is_resident:
            head.append(identity.code, style="bold #7dd3fc")
            head.append("  ·  常驻岛民", style="bold #f6c85f")
            head.append("\n她/他是一个会被留下来的声音，可以在所有版块发言。", style="#8ea3b8")
        else:
            head.append(identity.code, style="bold #c0ccd9")
            head.append("  ·  临时岛民（一次性）", style="#8ea3b8")
            head.append("\n这个代号只承载过一条发言，发完就退役，没有自己的档案页。", style="#8ea3b8")
        self.query_one("#person-head", Static).update(head)

        body = Text()
        if identity.is_resident:
            self._section(body, "简介", identity.bio)
            self._section(body, "性格", "、".join(identity.traits))
            self._section(body, "说话方式", identity.voice)
            self._section(body, "关注领域", "、".join(identity.interests))
            self._section(body, "长期记忆", identity.memory_md)
            body.append("发言历史（" + str(len(history)) + "）\n", style="bold #8fb3cc")
        else:
            body.append("把 ta 留住之后，会多出一张可以编辑的档案页，以后可以在任意版块发言。\n", style="#a7b7ca")
            body.append("发言历史（" + str(len(history)) + "）\n", style="bold #8fb3cc")

        container = self.query_one("#person-body", VerticalScroll)
        await container.remove_children()
        children: list = [Static(body, classes="profile-body")]
        for item in history:
            card = Text()
            card.append(f"[{item.board_name}] {item.thread_title}", style="bold #a9c7df")
            card.append(f"  ·  No.{item.no}  ·  {format_time(item.created_at)}\n", style="#738ba3")
            card.append(_clip(item.body, 320), style="#cfdae6")
            children.append(Static(card, classes="history-item"))
        await container.mount_all(children)
        container.scroll_home(animate=False)

    def _after_edit(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("档案已保存。", timeout=2)
        asyncio.create_task(self.refresh_data())

    def action_edit(self) -> None:
        identity = self._identity
        if identity is None:
            return
        if not identity.is_resident:
            self.app.notify("先按 l 留住 ta，才会有档案页可以编辑。", severity="warning", timeout=3)
            return
        self.app.push_screen(EditProfileScreen(identity), self._after_edit)

    def action_keep(self) -> None:
        identity = self._identity
        if identity is None:
            return
        if identity.is_resident:
            self.app.notify("它已经是常驻岛民了。按 e 可以编辑档案。", timeout=3)
            return
        try:
            _app(self).ctx.service.promote_identity(identity.id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="error", timeout=5)
            return
        self.app.notify(f"已留住 {identity.code}。现在它是一个常驻岛民了，按 e 可以写档案。", timeout=4)
        asyncio.create_task(self.refresh_data())

    def action_settings(self) -> None:
        self.app.open_settings()

    def action_back(self) -> None:
        self.app.pop_screen()


class MeScreen(RefreshableScreen):
    """'我'的主页：个人资料、我的串、我的回复、浏览历史。"""

    BINDINGS = [
        Binding("1", "mode_threads", "我的串"),
        Binding("2", "mode_replies", "我的回复"),
        Binding("3", "mode_history", "浏览历史"),
        Binding("e", "edit_bio", "编辑简介"),
        Binding("s", "settings", "API 设置"),
        Binding("escape", "back", "返回", show=False),
        Binding("q", "back", "返回"),
    ]
    MODE_LABELS = {"threads": "我的串", "replies": "我的回复", "history": "浏览历史"}

    def __init__(self, mode: str = "threads"):
        super().__init__()
        self.mode = mode if mode in self.MODE_LABELS else "threads"
        self._option_threads: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        yield Static(id="me-head", classes="topbar")
        yield Static(id="me-tabs", classes="statusline")
        yield OptionList(id="me-list")
        yield Footer()

    async def on_mount(self) -> None:
        await self.refresh_data()
        self.query_one("#me-list", OptionList).focus()

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        identity = ctx.service.get_identity(OWNER_ID)
        stats = ctx.service.my_stats()
        settings = ctx.settings()
        head = Text()
        head.append("我", style="bold #ffd166")
        head.append("  ·  岛主 / 唯一的真人岛民", style="bold #e8f1fb")
        head.append(
            f"\n加入于 {identity.created_at[:10]}    ·    发串 {stats['threads']}    ·    回复 {stats['replies']}"
            f"    ·    常驻岛民 {stats['residents']}    ·    逛过 {stats['visited']} 个串",
            style="#8ea3b8",
        )
        head.append(
            "\n" + (settings.owner_bio or "（还没有简介。按 e 写一句。）"),
            style="#d5e0eb" if settings.owner_bio else "#71869b",
        )
        self.query_one("#me-head", Static).update(head)

        tabs = Text()
        for index, (mode, label) in enumerate(self.MODE_LABELS.items(), start=1):
            if index > 1:
                tabs.append("      ")
            active = mode == self.mode
            tabs.append(
                f"{'●' if active else '○'} {index} {label}",
                style="bold #f3f8fd" if active else "#748ba2",
            )
        tabs.append("\n按 1 / 2 / 3 切换视图；浏览历史只记录你点开过的串。", style="#667d94")
        self.query_one("#me-tabs", Static).update(tabs)

        options: list[Option] = []
        self._option_threads = {}
        if self.mode == "threads":
            for thread in ctx.service.list_my_threads():
                key = f"t:{thread.id}"
                self._option_threads[key] = thread.id
                prompt = Text()
                prompt.append(thread.title, style="bold #e8f1fb")
                prompt.append(
                    f"   · {thread.board_name} · {thread.reply_count} 回复 · {format_time(thread.last_activity_at)}",
                    style="#7e95ac",
                )
                options.append(Option(prompt, id=key))
            empty_text = "你还没有发过串。去版块广场按 n 发第一条吧。"
        elif self.mode == "replies":
            for item in ctx.service.list_my_replies():
                key = f"r:{item.thread_id}:{item.no}"
                self._option_threads[key] = item.thread_id
                prompt = Text()
                prompt.append(f"No.{item.no}  ", style="bold #ffd166")
                prompt.append(f"[{item.board_name}] {item.thread_title}", style="bold #e8f1fb")
                prompt.append(f"  —  {_clip(item.body, 46)}", style="#9fb2c6")
                prompt.append(f"  · {format_time(item.created_at)}", style="#687f96")
                options.append(Option(prompt, id=key))
            empty_text = "你还没有回复过。进入任意一个已成串的串，按 r 说点什么。"
        else:
            for item in ctx.service.get_visit_history():
                key = f"v:{item.thread_id}"
                self._option_threads[key] = item.thread_id
                prompt = Text()
                prompt.append(item.thread_title, style="bold #e8f1fb")
                prompt.append(
                    f"   · {item.board_name} · {item.reply_count} 回复 · 逛过 {item.view_count} 次"
                    f" · {format_time(item.visited_at)}",
                    style="#7e95ac",
                )
                options.append(Option(prompt, id=key))
            empty_text = "还没有浏览历史。点开任意一个串，它就会出现在这里。"

        option_list = self.query_one("#me-list", OptionList)
        option_list.clear_options()
        if options:
            option_list.add_options(options)
            option_list.highlighted = 0
        else:
            option_list.add_options([Option(empty_text, disabled=True)])

    @on(OptionList.OptionSelected, "#me-list")
    def _open_item(self, event: OptionList.OptionSelected) -> None:
        thread_id = self._option_threads.get(event.option.id or "")
        if thread_id:
            self.app.push_screen(ThreadScreen(thread_id))

    def _set_mode(self, mode: str) -> None:
        if mode == self.mode:
            return
        self.mode = mode
        asyncio.create_task(self.refresh_data())

    def action_mode_threads(self) -> None:
        self._set_mode("threads")

    def action_mode_replies(self) -> None:
        self._set_mode("replies")

    def action_mode_history(self) -> None:
        self._set_mode("history")

    def _after_bio(self, saved: bool | None) -> None:
        if saved:
            self.app.notify("简介已保存。", timeout=2)
        asyncio.create_task(self.refresh_data())

    def action_edit_bio(self) -> None:
        self.app.push_screen(EditMeScreen(), self._after_bio)

    def action_settings(self) -> None:
        self.app.open_settings()

    def action_back(self) -> None:
        self.app.pop_screen()


class ReportsScreen(RefreshableScreen):
    """Manually requested weekly digests (whole island, or one board)."""

    BINDINGS = [
        Binding("g", "generate", "生成本周周报"),
        Binding("s", "settings", "API 设置"),
        Binding("escape", "back", "返回", show=False),
        Binding("q", "back", "返回"),
    ]

    def __init__(self, board_id: str | None = None, focus_report_id: str | None = None):
        super().__init__()
        self.board_id = board_id
        self._target_id = board_id or "global"
        self._reports: dict[str, Report] = {}
        self._focus_report_id = focus_report_id

    def compose(self) -> ComposeResult:
        yield Static(id="report-head", classes="topbar")
        yield OptionList(id="report-list")
        with VerticalScroll(id="report-body"):
            yield Static(id="report-text", classes="report-text")
        yield Footer()

    async def on_mount(self) -> None:
        await self.refresh_data()
        self.query_one("#report-list", OptionList).focus()

    async def _load_data(self) -> None:
        ctx = _app(self).ctx
        scope_name = "全岛"
        if self.board_id is not None:
            try:
                scope_name = ctx.service.get_board(self.board_id).name
            except Exception:  # noqa: BLE001
                scope_name = "版块"
        reports = ctx.service.list_reports(self.board_id, 50)
        self._reports = {report.id: report for report in reports}
        jobs = [job for job in ctx.service.jobs_for_target(self._target_id) if job.kind == "weekly_report"]

        head = Text()
        head.append(f"周报 · {scope_name}", style="bold #f3f8fd")
        status = "按 g 生成本周（最近 7 天）的周报；每次生成都是一次由你主动发起的内容压缩。"
        if jobs and jobs[0].status in ("queued", "running"):
            status = "岛民正在把这一周压缩成周报……"
        elif jobs and jobs[0].status == "failed":
            status = "上次周报生成失败：" + _clip(jobs[0].error or "未知错误", 110) + "    再按 g 重新生成"
        head.append("\n" + status, style="#8ea3b8")
        self.query_one("#report-head", Static).update(head)

        option_list = self.query_one("#report-list", OptionList)
        old = option_list.highlighted_option.id if option_list.highlighted_option else None
        options: list[Option] = []
        ids: list[str] = []
        for report in reports:
            prompt = Text()
            prompt.append(report.title, style="bold #e8f1fb")
            prompt.append(
                f"   · 周报号 {report.code} · {report.scope_name} · {report.period_start[:10]} ~ {report.period_end[:10]}"
                f" · {format_time(report.created_at)}",
                style="#7e95ac",
            )
            options.append(Option(prompt, id=report.id))
            ids.append(report.id)
        option_list.clear_options()
        if options:
            option_list.add_options(options)
            if old in ids:
                chosen = ids.index(old)
            elif self._focus_report_id in ids:
                chosen = ids.index(self._focus_report_id)
            else:
                chosen = 0
            self._focus_report_id = None
            option_list.highlighted = chosen
            self._show_report(ids[option_list.highlighted or 0])
            if self.app.screen is self:
                self.call_after_refresh(option_list.focus)
        else:
            option_list.add_options([Option("还没有周报。按 g 生成第一份。", disabled=True)])
            self.query_one("#report-text", Static).update(
                Text(
                    "还没有周报。\n\n按 g 生成本周周报（最近 7 天）。每一份生成后会永久留在这里，"
                    "可以点击正文里的 >>串号 或 >>串号/No.N 跳到对应的串或楼层。",
                    style="#8196ab",
                )
            )

    def _show_report(self, report_id: str) -> None:
        report = self._reports.get(report_id)
        if report is None:
            return
        content = Text()
        content.append(report.title + "\n", style="bold #f3f8fd")
        content.append(
            f"周报号 {report.code} · {report.scope_name} · {report.period_start[:10]} ~ {report.period_end[:10]} · "
            f"生成于 {format_time(report.created_at)}\n",
            style="#7e95ac",
        )
        try:
            stats = json.loads(report.stats_json or "{}")
        except ValueError:
            stats = {}
        if isinstance(stats, dict) and stats:
            content.append(
                f"本期 {stats.get('posts', 0)} 条发言 · {stats.get('active_threads', 0)} 个活跃串 · "
                f"{stats.get('new_threads', 0)} 个新串 · {stats.get('residents_posting', 0)} 位常驻岛民发言\n",
                style="#8ea3b8",
            )
        content.append("\n")
        content.append_text(render_body_text(report.body))
        self.query_one("#report-text", Static).update(content)
        self.call_after_refresh(self.query_one("#report-body", VerticalScroll).scroll_home, animate=False)

    @on(OptionList.OptionHighlighted, "#report-list")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id:
            self._show_report(event.option.id)

    @on(OptionList.OptionSelected, "#report-list")
    def _selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self._show_report(event.option.id)

    def action_generate(self) -> None:
        ctx = _app(self).ctx
        try:
            ctx.service.request_weekly_report(self.board_id)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(str(exc), severity="warning", timeout=4)
            return
        if ctx.ai_ready():
            self.app.kick_generation()
            self.app.notify("岛民正在整理周报…", timeout=3)
        else:
            self.app.notify("还没有设置 API Key；设置后才会生成周报。", severity="warning", timeout=5)
            self.app.open_settings()
        asyncio.create_task(self.refresh_data())

    def action_open_reference(self, reference: str) -> None:
        navigate_reference(self, reference)

    def action_settings(self) -> None:
        self.app.open_settings()

    def action_back(self) -> None:
        self.app.pop_screen()
