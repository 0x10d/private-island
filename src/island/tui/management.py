"""Action menus, confirmations, post editing, styles and board merging."""
from __future__ import annotations

from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from ..contract import MAX_REPLY_ITEMS
from ..models import Board, PostView, StylePreset, ThreadSummary

if TYPE_CHECKING:
    from .app import IslandApp


def _app(screen: ModalScreen) -> "IslandApp":
    return cast("IslandApp", screen.app)


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ConfirmScreen(ModalScreen[bool]):
    """A small, safe confirmation dialog. Focus starts on cancel."""

    BINDINGS = [Binding("escape", "cancel", "取消", show=False)]

    def __init__(self, title: str, message: str, confirm_label: str = "确认", danger: bool = True):
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label
        self._danger = danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog dialog-confirm"):
            yield Static(self._title, classes="dialog-title")
            yield Static(self._message, classes="confirm-message", markup=False)
            with Horizontal(classes="dialog-buttons"):
                yield Button("取消", id="cancel")
                yield Button(self._confirm_label, variant="error" if self._danger else "primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#cancel", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#confirm")
    def _confirm(self) -> None:
        self.dismiss(True)


class ActionMenuScreen(ModalScreen[str | None]):
    """A list of commands for the currently selected item."""

    BINDINGS = [Binding("escape", "cancel", "取消", show=False)]

    def __init__(
        self,
        title: str,
        hint: str,
        options: list[tuple[str, str]],
        *,
        destructive: set[str] | None = None,
    ):
        super().__init__()
        self._title = title
        self._hint = hint
        self._options = options
        self._destructive = destructive or set()

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog dialog-menu"):
            yield Static(self._title, classes="dialog-title")
            yield Static(self._hint, classes="hint")
            yield OptionList(id="action-list")
            yield Static("↑↓ 选择 · Enter 执行 · Esc 取消", classes="hint")

    def on_mount(self) -> None:
        option_list = self.query_one("#action-list", OptionList)
        options: list[Option] = []
        for action_id, label in self._options:
            prompt = Text(label, style="#ff8a80" if action_id in self._destructive else "#e8f1fb")
            options.append(Option(prompt, id=action_id))
        option_list.add_options(options)
        if options:
            option_list.highlighted = 0
        option_list.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#action-list")
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class SummonScreen(ModalScreen[int | None]):
    """Choose how many islanders '让岛民写' should bring in."""

    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("enter", "submit", "让岛民写", show=False),
    ]

    def __init__(self, default_count: int = 3, pending_count: int = 0):
        super().__init__()
        self._default_count = default_count
        self._pending_count = pending_count

    def compose(self) -> ComposeResult:
        pending_hint = (
            f"有 {self._pending_count} 位岛民正等着回你，他们会在下一批里被强制包含。"
            if self._pending_count
            else ""
        )
        with Vertical(classes="dialog dialog-confirm"):
            yield Static("让岛民写", classes="dialog-title")
            yield Static(
                f"这次想摇多少位岛民？每位会写一条新的回复，最多 {MAX_REPLY_ITEMS} 位。"
                "本串记住的岛民会优先被叫回来，也可以加入新岛民。"
                + pending_hint,
                classes="confirm-message",
            )
            yield Label(f"数量（1–{MAX_REPLY_ITEMS}）")
            yield Input(value=str(self._default_count), id="summon-count")
            yield Static("", id="summon-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("取消", id="cancel")
                yield Button("让岛民写", variant="primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#summon-count", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_submit(self) -> None:
        raw = self.query_one("#summon-count", Input).value.strip()
        try:
            count = int(raw)
        except ValueError:
            self.query_one("#summon-error", Static).update(Text(f"请输入 1–{MAX_REPLY_ITEMS} 的整数。", style="#ff7b72"))
            return
        if not 1 <= count <= MAX_REPLY_ITEMS:
            self.query_one("#summon-error", Static).update(Text(f"数量需要在 1–{MAX_REPLY_ITEMS} 之间。", style="#ff7b72"))
            return
        self.dismiss(count)

    @on(Input.Submitted, "#summon-count")
    def _submitted(self) -> None:
        self.action_submit()

    @on(Button.Pressed, "#confirm")
    def _confirm(self) -> None:
        self.action_submit()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.action_cancel()


class EditPostScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, post: PostView):
        super().__init__()
        self.post = post

    def compose(self) -> ComposeResult:
        who = "我" if self.post.author_kind == "owner" else self.post.author_code
        with Vertical(classes="dialog dialog-wide"):
            yield Static(f"编辑 No.{self.post.no} · {who}", classes="dialog-title")
            yield Static(
                "直接改写这条发言的文字。保存后，之后的生成和阅读都会使用新文字；"
                "原有楼号不变。",
                classes="hint",
            )
            yield TextArea(self.post.body, id="edit_post_body")
            yield Static("", id="edit-post-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存修改", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#edit_post_body", TextArea).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        try:
            _app(self).ctx.service.edit_post(self.post.id, self.query_one("#edit_post_body", TextArea).text)
        except Exception as exc:  # noqa: BLE001
            self.query_one("#edit-post-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class ThreadStyleScreen(ModalScreen[bool]):
    """Choose a speech-style preset and optional extra rules for one thread."""

    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, thread_id: str):
        super().__init__()
        self.thread_id = thread_id

    def compose(self) -> ComposeResult:
        ctx = _app(self).ctx
        thread = ctx.service.get_thread(self.thread_id)
        styles = ctx.service.list_styles()
        default_style = next((style for style in styles if style.is_default), None)
        default_name = default_style.name if default_style else "（无）"
        with Vertical(classes="dialog dialog-wide dialog-style"):
            yield Static(f"本串文风 · {thread.title}", classes="dialog-title")
            yield Static(
                "选择这串里岛民发言时使用的风格方案；不选就继承全局默认。"
                "下面的追加要求只作用于这个串。首页按 y 可以管理文风方案。",
                classes="hint",
            )
            yield Label(f"文风方案（当前全局默认：{default_name}）")
            yield OptionList(id="thread-style-list")
            yield Label("本串追加文风要求（可选）")
            yield TextArea(
                thread.style_prompt,
                id="thread_style_prompt",
                placeholder="例：少用比喻和破折号；一次只说一个点；语气再随意一点……",
            )
            yield Static("", id="thread-style-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        ctx = _app(self).ctx
        thread = ctx.service.get_thread(self.thread_id)
        option_list = self.query_one("#thread-style-list", OptionList)
        styles = ctx.service.list_styles()
        options: list[Option] = [Option("继承全局默认", id="inherit")]
        ids = ["inherit"]
        for style in styles:
            prompt = Text()
            prompt.append("● " if style.is_default else "○ ", style="#f6c85f" if style.is_default else "#7d92a8")
            prompt.append(style.name, style="bold #e8f1fb")
            prompt.append(f"  {_clip(style.instructions, 46)}", style="#8097ad")
            options.append(Option(prompt, id=style.id))
            ids.append(style.id)
        option_list.add_options(options)
        option_list.highlighted = ids.index(thread.style_id) if thread.style_id in ids else 0
        option_list.focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        option = self.query_one("#thread-style-list", OptionList).highlighted_option
        style_id = "" if option is None or option.id == "inherit" else (option.id or "")
        try:
            ctx.service.set_thread_style(
                self.thread_id, style_id, self.query_one("#thread_style_prompt", TextArea).text
            )
        except Exception as exc:  # noqa: BLE001
            self.query_one("#thread-style-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class EditStyleScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, style: StylePreset | None = None):
        super().__init__()
        self.style = style

    def compose(self) -> ComposeResult:
        style = self.style
        with Vertical(classes="dialog dialog-wide"):
            yield Static("编辑文风方案" if style else "新建文风方案", classes="dialog-title")
            yield Static(
                "写一份直接给岛民看的发言规范，例如字数、语气、该避免的句式和口头禅。"
                "它会作为硬性风格要求附加在版块设定之后。",
                classes="hint",
            )
            yield Label("方案名")
            yield Input(value=style.name if style else "", placeholder="例如：短句省流、冷面克制", id="style_name")
            yield Label("发言风格说明")
            yield TextArea(style.instructions if style else "", id="style_instructions")
            yield Static("", id="edit-style-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#style_name", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        name = self.query_one("#style_name", Input).value
        instructions = self.query_one("#style_instructions", TextArea).text
        try:
            if self.style is None:
                ctx.service.create_style(name, instructions)
            else:
                ctx.service.update_style(self.style.id, name, instructions)
        except Exception as exc:  # noqa: BLE001
            self.query_one("#edit-style-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class StyleManagerScreen(ModalScreen[bool]):
    """Prompt/style preset library. No third-party plugin loader, on purpose."""

    BINDINGS = [
        Binding("escape", "close", "关闭", show=False),
        Binding("n", "new", "新建", show=False),
        Binding("e", "edit", "编辑", show=False),
        Binding("d", "delete", "删除", show=False),
        Binding("space", "make_default", "设为默认", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog dialog-wide dialog-style-manager"):
            yield Static("文风方案管理", classes="dialog-title")
            yield Static(
                "这些是直接规范 AI 岛民发言风格的提示词方案。带 ● 的是全局默认，"
                "所有没单独设置文风的串都会用它；在串页按 w 可以给某一串单独选方案或加要求。"
                "Enter 不执行操作，请用下方按钮或 n 新建 / e 编辑 / 空格设为默认 / d 删除。",
                classes="hint",
            )
            yield OptionList(id="style-list")
            yield Static("", id="style-manager-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("新建", id="style-new")
                yield Button("编辑选中", id="style-edit")
                yield Button("设为全局默认", id="style-default")
                yield Button("删除选中", id="style-delete")
                yield Button("关闭", id="style-close")

    def on_mount(self) -> None:
        self._reload()
        self.query_one("#style-list", OptionList).focus()

    def refresh_data(self) -> None:
        if self.is_mounted:
            self._reload()

    def _reload(self) -> None:
        service = _app(self).ctx.service
        option_list = self.query_one("#style-list", OptionList)
        old = option_list.highlighted_option.id if option_list.highlighted_option else None
        styles = service.list_styles()
        options: list[Option] = []
        ids: list[str] = []
        for style in styles:
            prompt = Text()
            prompt.append("● " if style.is_default else "○ ", style="#f6c85f" if style.is_default else "#748ba2")
            prompt.append(style.name, style="bold #e8f1fb")
            prompt.append("  内置" if style.builtin else "  自定义", style="#6d8399")
            prompt.append(f"  · {_clip(style.instructions, 48)}", style="#8ea3b8")
            options.append(Option(prompt, id=style.id))
            ids.append(style.id)
        option_list.clear_options()
        option_list.add_options(options or [Option("还没有文风方案。按 n 新建一个。", disabled=True)])
        if ids:
            option_list.highlighted = ids.index(old) if old in ids else 0

    def _error(self, message: str) -> None:
        self.query_one("#style-manager-error", Static).update(Text(message, style="#ff7b72"))

    def _selected(self) -> StylePreset | None:
        option = self.query_one("#style-list", OptionList).highlighted_option
        if option is None or option.id is None:
            return None
        return _app(self).ctx.service.get_style(option.id)

    def action_close(self) -> None:
        self.dismiss(True)

    def _after_change(self, changed: bool | None) -> None:
        self._error("")
        self._reload()

    def action_new(self) -> None:
        self.app.push_screen(EditStyleScreen(None), self._after_change)

    def action_edit(self) -> None:
        style = self._selected()
        if style is None:
            self._error("先选中一个文风方案。")
            return
        self.app.push_screen(EditStyleScreen(style), self._after_change)

    def action_make_default(self) -> None:
        style = self._selected()
        if style is None:
            self._error("先选中一个文风方案。")
            return
        try:
            _app(self).ctx.service.set_default_style(style.id)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self._error("")
        self._reload()

    def action_delete(self) -> None:
        style = self._selected()
        if style is None:
            self._error("先选中一个文风方案。")
            return
        self.app.push_screen(
            ConfirmScreen(
                "删除文风方案",
                f"删除「{style.name}」？使用它的串会回到继承默认；全局默认被删时会自动选另一个方案。",
                "删除方案",
                danger=True,
            ),
            self._confirmed_delete,
        )

    def _confirmed_delete(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        style = self._selected()
        if style is None:
            return
        try:
            _app(self).ctx.service.delete_style(style.id)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self._error("")
        self._reload()

    @on(Button.Pressed, "#style-new")
    def _new_clicked(self) -> None:
        self.action_new()

    @on(Button.Pressed, "#style-edit")
    def _edit_clicked(self) -> None:
        self.action_edit()

    @on(Button.Pressed, "#style-default")
    def _default_clicked(self) -> None:
        self.action_make_default()

    @on(Button.Pressed, "#style-delete")
    def _delete_clicked(self) -> None:
        self.action_delete()

    @on(Button.Pressed, "#style-close")
    def _close_clicked(self) -> None:
        self.action_close()


class MergeBoardsScreen(ModalScreen[str | None]):
    """Merge two boards into a new board, choosing which threads survive."""

    BINDINGS = [Binding("escape", "cancel", "取消", show=False)]

    def __init__(self, board_a_id: str, board_b_id: str):
        super().__init__()
        self.board_a_id = board_a_id
        self.board_b_id = board_b_id
        self._threads: list[ThreadSummary] = []
        self._involved: set[str] = set()
        self._selected: set[str] = set()
        self._a: Board | None = None
        self._b: Board | None = None

    def compose(self) -> ComposeResult:
        service = _app(self).ctx.service
        self._a = service.get_board(self.board_a_id)
        self._b = service.get_board(self.board_b_id)
        self._threads = service.list_threads(self.board_a_id) + service.list_threads(self.board_b_id)
        # Involved threads and my own threads first; within each group newest first.
        self._threads.sort(key=lambda t: t.last_activity_at, reverse=True)
        self._threads.sort(key=lambda t: not t.owner_involved)
        self._involved = {thread.id for thread in self._threads if thread.owner_involved}
        self._selected = set(self._involved)
        default_name = f"{self._a.name} × {self._b.name}"
        if len(default_name) > 40:
            default_name = (self._a.name[:18] + " × " + self._b.name[:18])[:40]
        default_brief = f"{self._a.brief}；{self._b.brief}".strip("；")[:800]
        news_note = ""
        if self._a.kind == "news" or self._b.kind == "news":
            news_note = "\n其中一个版块是新闻版，合并后的新板块会保留新闻属性与 RSS 订阅。"
        with Vertical(classes="dialog dialog-tall dialog-merge"):
            yield Static("合并版块", classes="dialog-title")
            yield Static(
                "两个旧版块会合成一个新版块。下面默认勾选「我发过或回复过」的串；"
                "未勾选的串会连同全部回复一起删除，勾选的串会移到新板块。"
                "新板块的系统提示词先留空，随后由 AI 按新名字和简介重写。" + news_note,
                classes="hint",
            )
            yield Label("新版块名")
            yield Input(value=default_name, id="merge_name")
            yield Label("新版块简介")
            yield TextArea(default_brief, id="merge_brief", compact=True)
            yield Static("", id="merge-summary", classes="hint")
            yield OptionList(id="merge-list")
            yield Static("", id="merge-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("合并所选", variant="error", id="merge_confirm")
                yield Button("全选", id="merge_all")
                yield Button("只留我参与的", id="merge_involved")
                yield Button("全不选", id="merge_none")
                yield Button("取消", id="merge_cancel")

    def on_mount(self) -> None:
        self._rebuild_options(0)
        self.query_one("#merge-list", OptionList).focus()

    def _rebuild_options(self, highlight: int | None = None) -> None:
        option_list = self.query_one("#merge-list", OptionList)
        if highlight is None:
            current = option_list.highlighted_option
            highlight = current.id if current is not None else None
            # current is an Option, not an index: use its id below.
            old_id = highlight
        else:
            old_id = None
        options: list[Option] = []
        ids: list[str] = []
        for thread in self._threads:
            checked = thread.id in self._selected
            prompt = Text()
            prompt.append("☑ " if checked else "☐ ", style="bold #7dd3fc" if checked else "#60768b")
            prompt.append(thread.title, style="bold #e8f1fb")
            meta = f"   [{thread.board_name}]"
            if thread.owner_involved:
                meta += " · 我参与过"
            if thread.is_stub:
                meta += " · 草稿"
            prompt.append(meta, style="#8ea3b8")
            options.append(Option(prompt, id=thread.id))
            ids.append(thread.id)
        option_list.clear_options()
        option_list.add_options(options or [Option("两个版块都没有可合并的串。", disabled=True)])
        if ids:
            if old_id is not None and old_id in ids:
                option_list.highlighted = ids.index(old_id)
            elif isinstance(highlight, int) and 0 <= highlight < len(ids):
                option_list.highlighted = highlight
            else:
                option_list.highlighted = 0
        remaining = len(self._threads) - len(self._selected)
        self.query_one("#merge-summary", Static).update(
            Text(
                f"已勾选并保留 {len(self._selected)} 个串 · 将删除 {remaining} 个串（含全部回复） · "
                f"我参与过 {len(self._involved)} 个",
                style="#8fb3cc",
            )
        )

    @on(OptionList.OptionSelected, "#merge-list")
    def _toggle(self, event: OptionList.OptionSelected) -> None:
        if not event.option.id:
            return
        thread_id = event.option.id
        if thread_id in self._selected:
            self._selected.remove(thread_id)
        else:
            self._selected.add(thread_id)
        option_list = self.query_one("#merge-list", OptionList)
        index = option_list.get_option_index(thread_id) if option_list.option_count else 0
        self._rebuild_options(index)

    def _set_selection(self, selected: set[str]) -> None:
        self._selected = set(selected)
        option_list = self.query_one("#merge-list", OptionList)
        option_list.highlighted = option_list.highlighted or 0
        self._rebuild_options(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#merge_all")
    def _all(self) -> None:
        self._set_selection({thread.id for thread in self._threads})

    @on(Button.Pressed, "#merge_involved")
    def _involved_only(self) -> None:
        self._set_selection(set(self._involved))

    @on(Button.Pressed, "#merge_none")
    def _none(self) -> None:
        self._set_selection(set())

    @on(Button.Pressed, "#merge_cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()

    def action_merge(self) -> None:
        self._show_confirm()

    @on(Button.Pressed, "#merge_confirm")
    def _confirm_clicked(self) -> None:
        self._show_confirm()

    def _show_confirm(self) -> None:
        a, b = self._a, self._b
        if a is None or b is None:
            return
        name = self.query_one("#merge_name", Input).value.strip() or "（空）"
        removed = len(self._threads) - len(self._selected)
        message = (
            f"把「{a.name}」和「{b.name}」合并为「{name}」。\n"
            f"保留 {len(self._selected)} 个串，删除 {removed} 个串（连同全部回复）。\n"
            "原两个版块会消失。删除不可撤销，只能从备份恢复。"
        )
        self.app.push_screen(
            ConfirmScreen("确认合并版块", message, "确认合并", danger=True),
            self._confirmed,
        )

    def _confirmed(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        try:
            board = _app(self).ctx.service.merge_boards(
                self.board_a_id,
                self.board_b_id,
                new_name=self.query_one("#merge_name", Input).value,
                new_brief=self.query_one("#merge_brief", TextArea).text,
                keep_thread_ids=self._selected,
            )
        except Exception as exc:  # noqa: BLE001
            self.query_one("#merge-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(board.id)
