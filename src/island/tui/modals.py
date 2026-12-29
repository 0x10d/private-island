from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static, Switch, TextArea
from textual.widgets.option_list import Option

from .. import drafting, rss
from ..activity import sample_delay_seconds
from ..config import Settings
from ..llm import LLMError, chat_completions_url
from ..models import Board, Identity
from ..service import ServiceError

if TYPE_CHECKING:
    from .app import IslandApp


def _app(screen: ModalScreen) -> "IslandApp":
    return cast("IslandApp", screen.app)


def _split_tags(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,，、\n]", text) if part.strip()]


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _start_draft_continue(
    screen: ModalScreen,
    *,
    error_id: str,
    button_id: str,
    thread_id: str | None = None,
    reply_to_no: int | None = None,
) -> None:
    """Ask the model to continue the text already in #body, without sending it."""
    area = screen.query_one("#body", TextArea)
    text = area.text
    ctx = _app(screen).ctx

    def show_error(message: str) -> None:
        screen.query_one(error_id, Static).update(Text(message, style="#ff7b72"))

    if not text.strip():
        show_error("先在正文里写几句话，再让 AI 接着写。")
        return
    if not ctx.ai_ready():
        show_error("还没有设置 API Key。按 s 设置后再试。")
        return
    button = screen.query_one(button_id, Button)
    button.disabled = True
    button.label = "续写中…"
    show_error("")

    def finish_error(message: str) -> None:
        if not screen.is_mounted:
            return
        button.disabled = False
        button.label = "接着写"
        show_error(message)

    def finish_ok(continuation: str) -> None:
        if not screen.is_mounted:
            return
        # Use the live textarea text so anything typed while waiting is not lost.
        area.load_text(drafting.append_continuation(area.text, continuation))
        area.move_cursor(area.document.end)
        button.disabled = False
        button.label = "接着写"
        show_error("")

    def work() -> None:
        try:
            continuation = drafting.continue_draft(
                ctx, text, thread_id=thread_id, reply_to_no=reply_to_no
            )
        except Exception as exc:  # noqa: BLE001
            screen.app.call_from_thread(finish_error, str(exc))
        else:
            screen.app.call_from_thread(finish_ok, continuation)

    screen.run_worker(work, thread=True, group="draft-continue", exit_on_error=False)


class SetupScreen(ModalScreen[bool]):
    """First-run and on-demand API settings. API Key input is masked."""

    BINDINGS = [
        Binding("escape", "cancel", "稍后", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def compose(self) -> ComposeResult:
        ctx = _app(self).ctx
        settings = ctx.settings()
        key_error = ""
        try:
            has_key = bool(ctx.api_key())
        except Exception as exc:  # noqa: BLE001
            has_key = False
            key_error = f"读取 API Key 失败：{exc}"
        source = ctx.secrets.describe()
        placeholder = f"已保存（{source}），留空保持不变" if has_key else "把 API Key 粘贴到这里（输入会被隐藏）"
        with Vertical(classes="dialog"):
            yield Static("私人群岛 · API 设置", classes="dialog-title")
            yield Static(
                "用你自己的 API 驱动岛民。默认填的是 DeepSeek 的 OpenAI 兼容接口；"
                "如果用的是别的服务，把接口地址和模型名一起改掉即可。"
                "API Key 只保存在本机，不会写进数据库、日志或导出包。",
                classes="hint",
            )
            yield Label("API Key")
            yield Input(password=True, placeholder=placeholder, id="key")
            yield Label("接口地址（OpenAI 兼容 Base URL）")
            yield Input(value=settings.base_url, id="base_url")
            yield Label("模型名")
            yield Input(value=settings.model, id="model")
            yield Static(key_error, id="setup-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存并进入", variant="primary", id="save")
                yield Button("稍后再说", id="cancel")

    def on_mount(self) -> None:
        try:
            has_key = bool(_app(self).ctx.api_key())
        except Exception:  # noqa: BLE001
            has_key = False
        self.query_one("#base_url" if has_key else "#key", Input).focus()

    def _error(self, message: str) -> None:
        self.query_one("#setup-error", Static).update(Text(message, style="#ff7b72"))

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        key = self.query_one("#key", Input).value.strip()
        base_url = self.query_one("#base_url", Input).value.strip()
        model = self.query_one("#model", Input).value.strip()
        if not base_url:
            self._error("接口地址不能为空。")
            return
        if not model:
            self._error("模型名不能为空。")
            return
        try:
            chat_completions_url(base_url)
        except LLMError as exc:
            self._error(str(exc))
            return
        try:
            had_key = bool(ctx.api_key())
        except Exception as exc:  # noqa: BLE001
            had_key = False
            self._error(f"读取已有 API Key 失败：{exc}")
            return
        if not key and not had_key:
            self._error("请填写 API Key；没有它岛民无法发言。")
            return
        if key:
            try:
                ctx.secrets.set_api_key(key)
            except Exception as exc:  # noqa: BLE001
                self._error(str(exc))
                return
        try:
            settings = ctx.settings()
            settings.base_url = base_url
            settings.model = model
            ctx.save_settings(settings)
        except Exception as exc:  # noqa: BLE001
            self._error(f"保存设置失败：{exc}")
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class NewBoardScreen(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
        Binding("ctrl+g", "continue_draft", "接着写", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static("新建版块", classes="dialog-title")
            yield Static("版块就是你的一个兴趣域。名字和兴趣设定随时可以再来改，先随手开一个也行。", classes="hint")
            yield Label("版块名")
            yield Input(placeholder="例如：天文学、方言、桌游设计", id="name")
            yield Label("兴趣设定（会交给 AI 理解这个版块关心什么）")
            yield TextArea(id="brief", placeholder="例如：星星、行星、宇宙学，以及半夜抬头看天时冒出来的问题。")
            yield Static("", id="board-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("创建", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#name", Input).focus()

    def _error(self, message: str) -> None:
        self.query_one("#board-error", Static).update(Text(message, style="#ff7b72"))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        name = self.query_one("#name", Input).value
        brief = self.query_one("#brief", TextArea).text
        try:
            board = _app(self).ctx.service.create_board(name, brief)
        except (ServiceError, Exception) as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.dismiss(board.id)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class NewThreadScreen(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, board_id: str):
        super().__init__()
        self.board_id = board_id

    def compose(self) -> ComposeResult:
        ctx = _app(self).ctx
        try:
            board = ctx.service.get_board(self.board_id)
            board_name = board.name
        except Exception:  # noqa: BLE001
            board_name = "当前版块"
        with Vertical(classes="dialog dialog-tall"):
            yield Static(f"在「{board_name}」发新串", classes="dialog-title")
            with VerticalScroll(id="new-thread-scroll"):
                yield Static("写下标题和正文，提交后岛民会自动接话。之后你随时可以再叫他们，或者回复其中一楼。", classes="hint")
                yield Label("标题")
                yield Input(placeholder="一句话，具体一点", id="title")
                yield Label("正文")
                yield TextArea(id="body", placeholder="把此刻的想法写下来……")
                yield Label("图片路径（可选；本地 PNG/JPEG/GIF/WebP，≤8MB；需要模型支持识图）")
                yield Input(placeholder="例如 D:\\图片\\草稿.png，留空表示纯文字", id="image_path")
                yield Static("", id="thread-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("接着写", id="continue_draft")
                yield Button("发串", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#title", Input).focus()

    def _error(self, message: str) -> None:
        self.query_one("#thread-error", Static).update(Text(message, style="#ff7b72"))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        title = self.query_one("#title", Input).value
        body = self.query_one("#body", TextArea).text
        image_path = self.query_one("#image_path", Input).value.strip() or None
        try:
            thread_id = _app(self).ctx.service.create_thread(
                self.board_id, title, body, image_path=image_path
            )
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.dismiss(thread_id)

    def action_continue_draft(self) -> None:
        _start_draft_continue(
            self, error_id="#thread-error", button_id="#continue_draft"
        )

    @on(Button.Pressed, "#continue_draft")
    def _continue_clicked(self) -> None:
        self.action_continue_draft()

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class ReplyScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "发送", show=False),
        Binding("ctrl+g", "continue_draft", "接着写", show=False),
    ]

    def __init__(self, thread_id: str, title: str, reply_to_no: int | None = None):
        super().__init__()
        self.thread_id = thread_id
        self.title = title
        self.reply_to_no = reply_to_no

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog dialog-wide"):
            target = f"回复 No.{self.reply_to_no} · " if self.reply_to_no is not None else "直接发言 · "
            yield Static(f"{target}{self.title}", classes="dialog-title")
            yield Static(
                (
                    f"这条回复会挂在 No.{self.reply_to_no} 下面。"
                    if self.reply_to_no is not None
                    else "这条回复会作为串里的新一楼。"
                )
                + "开启自动回复时，岛民会在之后按节奏接话；随时可以按 g 立刻召唤。",
                classes="hint",
            )
            yield TextArea(id="body", placeholder="写点什么……")
            yield Label("图片路径（可选；本地 PNG/JPEG/GIF/WebP，≤8MB；需要模型支持识图）")
            yield Input(placeholder="例如 D:\\图片\\截图.png，留空表示纯文字", id="image_path")
            yield Static("", id="reply-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("接着写", id="continue_draft")
                yield Button("发送", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#body", TextArea).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        body = self.query_one("#body", TextArea).text
        image_path = self.query_one("#image_path", Input).value.strip() or None
        try:
            settings = ctx.settings()
            auto = ctx.ai_ready() and settings.auto_reply_enabled
            delay = sample_delay_seconds(settings.auto_reply_avg_minutes) if auto else 0.0
            ctx.service.add_owner_reply(
                self.thread_id,
                body,
                auto_generate=auto,
                delay_seconds=delay,
                reply_to_no=self.reply_to_no,
                image_path=image_path,
            )
        except Exception as exc:  # noqa: BLE001
            self.query_one("#reply-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    def action_continue_draft(self) -> None:
        _start_draft_continue(
            self,
            error_id="#reply-error",
            button_id="#continue_draft",
            thread_id=self.thread_id,
            reply_to_no=self.reply_to_no,
        )

    @on(Button.Pressed, "#continue_draft")
    def _continue_clicked(self) -> None:
        self.action_continue_draft()

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class PeoplePickerScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "取消", show=False)]

    def __init__(self, identities: list[Identity]):
        super().__init__()
        self.identities = identities

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static("这串里出现过的岛民", classes="dialog-title")
            yield Static("选一位查看档案。临时岛民只有这一条发言，可以把它「留住」变成常驻；常驻岛民可以编辑档案。", classes="hint")
            yield OptionList(id="people-list")
            yield Static("Enter 查看 · Esc 返回", classes="hint")

    def on_mount(self) -> None:
        option_list = self.query_one("#people-list", OptionList)
        options: list[Option] = []
        for identity in self.identities:
            if identity.is_resident:
                badge = "  常驻"
                style = "#f6c85f"
            else:
                badge = "  一次性"
                style = "#92a4b8"
            prompt = Text.assemble((identity.code, f"bold {style}"), (badge, "dim"))
            options.append(Option(prompt, id=identity.id))
        option_list.add_options(options)
        if options:
            option_list.highlighted = 0
        option_list.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#people-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class EditProfileScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, identity: Identity):
        super().__init__()
        self.identity = identity

    def compose(self) -> ComposeResult:
        identity = self.identity
        with VerticalScroll(classes="dialog dialog-tall"):
            yield Static(f"编辑 {identity.code} 的档案", classes="dialog-title")
            yield Static("这些文字会在以后每次生成时提供给 AI，作为这位常驻岛民的性格和记忆。", classes="hint")
            yield Label("简介")
            yield TextArea(identity.bio, id="bio", compact=True)
            yield Label("性格标签（用逗号或顿号分开）")
            yield Input(value="，".join(identity.traits), placeholder="冷静，爱追问，冷幽默", id="traits")
            yield Label("说话方式")
            yield Input(value=identity.voice, placeholder="短句，喜欢先反问一句", id="voice")
            yield Label("关注领域（用逗号或顿号分开）")
            yield Input(value="，".join(identity.interests), placeholder="终端，排版，复古软件", id="interests")
            yield Label("长期记忆（可手改）")
            yield TextArea(identity.memory_md, id="memory", compact=True)
            yield Static("", id="profile-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#bio", TextArea).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        try:
            _app(self).ctx.service.update_resident_profile(
                self.identity.id,
                bio=self.query_one("#bio", TextArea).text,
                traits=_split_tags(self.query_one("#traits", Input).value),
                voice=self.query_one("#voice", Input).value,
                interests=_split_tags(self.query_one("#interests", Input).value),
                memory_md=self.query_one("#memory", TextArea).text,
            )
        except Exception as exc:  # noqa: BLE001
            self.query_one("#profile-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class ActivitySettingsScreen(ModalScreen[bool]):
    """Rhythm settings: timed replies, automatic drafts, random warming, RSS poll."""

    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def compose(self) -> ComposeResult:
        settings = _app(self).ctx.settings()
        with Vertical(classes="dialog dialog-tall"):
            yield Static("私人群岛 · 节奏设置", classes="dialog-title")
            with VerticalScroll(id="rhythm-scroll"):
                yield Static(
                    "岛民不是每次都立刻回复。自动生成只在你开启 API 且保持对应开关时发生；"
                    "在串页按 g 的手动召唤永远是立刻的。",
                    classes="hint",
                )
                yield Label("自动定时回复")
                yield Switch(value=settings.auto_reply_enabled, id="auto_reply")
                yield Static(
                    "开启后：你发新串或回帖，岛民会在平均等待时间左右自动出现。关闭后，只有你按 g 才会生成回复。"
                    "RSS 帖子点进去仍会立即生成第一批评论（那也算你主动打开）。",
                    classes="hint",
                )
                yield Label("平均等待时间（分钟，0 表示立即；实际在 0.5–1.5 倍之间随机）")
                yield Input(value=f"{settings.auto_reply_avg_minutes:g}", id="avg_minutes")

                yield Label("自动补充空壳帖（新闻版除外）")
                yield Switch(value=settings.auto_stub_enabled, id="auto_stub")
                yield Label("每个版块希望保有的草稿数量（0–8）")
                yield Input(value=str(settings.stub_target), id="stub_target")
                yield Label("两次自动补草稿的最短间隔（分钟）")
                yield Input(value=str(settings.stub_fill_interval_minutes), id="stub_interval")

                yield Label("随机预先展开一部分草稿")
                yield Switch(value=settings.warm_stub_enabled, id="warm_stub")
                yield Label("每个新草稿被随机选中的概率（%，0–100）")
                yield Input(value=f"{settings.warm_stub_probability * 100:g}", id="warm_pct")

                yield Label("新闻版 RSS 自动轮询间隔（分钟，至少 5）")
                yield Input(value=str(settings.rss_poll_minutes), id="rss_minutes")
                yield Label("周报模板提示词（留空使用内置模板）")
                yield TextArea(
                    settings.weekly_report_template,
                    id="weekly_template",
                    placeholder="可用 {scope}、{period} 占位符；留空使用内置模板",
                )
                yield Static(
                    "每期周报都会被存档并得到一个周报号；之后各版块的岛民可以读到它，并用 >>周报号 引用。"
                    "模板里建议要求引用具体串号和楼层。",
                    classes="hint",
                )
                yield Static("", id="rhythm-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#auto_reply", Switch).focus()

    def _error(self, message: str) -> None:
        self.query_one("#rhythm-error", Static).update(Text(message, style="#ff7b72"))

    def _number(self, selector: str, label: str, low: float, high: float) -> float:
        raw = self.query_one(selector, Input).value.strip()
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{label} 需要是一个数字。") from exc
        if not (low <= value <= high):
            raise ValueError(f"{label} 需要在 {low:g} 到 {high:g} 之间。")
        return value

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        try:
            avg = self._number("#avg_minutes", "平均等待时间", 0, 1440)
            target_value = self._number("#stub_target", "草稿数量", 0, 8)
            interval_value = self._number("#stub_interval", "补草稿间隔", 1, 1440)
            warm_pct = self._number("#warm_pct", "随机预热概率", 0, 100)
            rss_minutes = self._number("#rss_minutes", "RSS 轮询间隔", 5, 1440)
            if not target_value.is_integer() or not interval_value.is_integer() or not rss_minutes.is_integer():
                raise ValueError("草稿数量、补草稿间隔和 RSS 轮询间隔必须是整数。")
            settings = ctx.settings()
            settings.auto_reply_enabled = bool(self.query_one("#auto_reply", Switch).value)
            settings.auto_reply_avg_minutes = avg
            settings.auto_stub_enabled = bool(self.query_one("#auto_stub", Switch).value)
            settings.stub_target = int(target_value)
            settings.stub_fill_interval_minutes = int(interval_value)
            settings.warm_stub_enabled = bool(self.query_one("#warm_stub", Switch).value)
            settings.warm_stub_probability = warm_pct / 100.0
            settings.rss_poll_minutes = int(rss_minutes)
            template = self.query_one("#weekly_template", TextArea).text.strip()
            if len(template) > 6000:
                raise ValueError("周报模板提示词最多 6000 个字。")
            settings.weekly_report_template = template
            ctx.save_settings(settings)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class BoardSettingsScreen(ModalScreen[bool]):
    """Edit a board's name/brief and its optional, AI-writable system prompt."""

    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def __init__(self, board_id: str):
        super().__init__()
        self.board_id = board_id

    def compose(self) -> ComposeResult:
        board = _app(self).ctx.service.get_board(self.board_id)
        source = {"ai": "AI 生成", "manual": "我手写"}.get(board.prompt_source, "尚未生成")
        with Vertical(classes="dialog dialog-tall"):
            yield Static(f"版块设定 · {board.name}", classes="dialog-title")
            with VerticalScroll(id="board-settings-scroll"):
                yield Static(
                    "名字和简介决定版块的方向。系统提示词会追加到通用规则后，告诉岛民这里的氛围、常聊的话题和该避免什么。"
                    "可以留空：保存后下一次节奏检查会让 AI 根据名字和简介自动生成。",
                    classes="hint",
                )
                yield Label("版块名")
                yield Input(value=board.name, id="board_name")
                yield Label("兴趣设定 / 简介")
                yield TextArea(board.brief, id="board_brief", compact=True)
                yield Label(f"版块系统提示词（当前来源：{source}；留空 = 让 AI 生成，手改 = 以你为准）")
                yield TextArea(board.system_prompt, id="system_prompt", placeholder="留空则由 AI 根据版块名和简介生成……")
                yield Static("", id="board-settings-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("让 AI 重写提示词", id="rewrite_prompt")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#board_name", Input).focus()

    def _error(self, message: str) -> None:
        self.query_one("#board-settings-error", Static).update(Text(message, style="#ff7b72"))

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        try:
            ctx.service.update_board(
                self.board_id,
                name=self.query_one("#board_name", Input).value,
                brief=self.query_one("#board_brief", TextArea).text,
                system_prompt=self.query_one("#system_prompt", TextArea).text,
            )
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.dismiss(True)

    def _rewrite(self) -> None:
        ctx = _app(self).ctx
        if not ctx.ai_ready():
            self._error("还没有设置 API Key，无法让 AI 重写提示词。")
            return
        try:
            ctx.service.request_board_prompt(self.board_id, force=True)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#rewrite_prompt")
    def _rewrite_clicked(self) -> None:
        self._rewrite()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()


class FeedsScreen(ModalScreen[bool]):
    """Manage RSS/Atom feeds for the news board; fetching needs no API key."""

    BINDINGS = [
        Binding("escape", "close", "关闭", show=False),
        Binding("ctrl+s", "add", "添加并抓取", show=False),
    ]

    def __init__(self, board_id: str):
        super().__init__()
        self.board_id = board_id

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog dialog-tall"):
            yield Static("新闻版 · RSS 订阅源", classes="dialog-title")
            yield Static(
                "订阅源的新条目会伪装成普通随机岛民发的帖子：标题和一楼就是 RSS 内容（保留原文链接）。"
                "它们进入新闻版后，点进帖子才会让 AI 岛民评论。首次抓取取最新 3 条，之后每次最多 5 条新内容。",
                classes="hint",
            )
            yield OptionList(id="feed-list")
            yield Label("添加 RSS / Atom 地址")
            yield Input(placeholder="https://example.com/feed.xml", id="feed_url")
            yield Static("", id="feeds-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("添加并抓取", variant="primary", id="add_feed")
                yield Button("立即抓取", id="fetch_feed")
                yield Button("删除选中", id="delete_feed")
                yield Button("关闭", id="close_feeds")

    def on_mount(self) -> None:
        self._reload()
        self.query_one("#feed_url", Input).focus()

    def refresh_data(self) -> None:
        if self.is_mounted:
            self._reload()

    def _selected_feed_id(self) -> str | None:
        option = self.query_one("#feed-list", OptionList).highlighted_option
        return option.id if option is not None else None

    def _reload(self) -> None:
        service = _app(self).ctx.service
        feeds = service.list_feeds(self.board_id)
        option_list = self.query_one("#feed-list", OptionList)
        old = self._selected_feed_id()
        options: list[Option] = []
        ids: list[str] = []
        for feed in feeds:
            active = False
            job_rows = service.jobs_for_target(feed.id, limit=12)
            latest_fetch = next((job for job in job_rows if job.kind == "rss_fetch"), None)
            active = latest_fetch is not None and latest_fetch.status in ("queued", "running")
            prompt = Text()
            prompt.append(feed.title or feed.url, style="bold #e8f1fb")
            if feed.title:
                prompt.append(f"  {_clip(feed.url, 34)}", style="#7f93a8")
            if active:
                state = "抓取中…"
            elif feed.last_error:
                state = "错误：" + _clip(feed.last_error, 34)
            elif feed.last_success_at:
                state = f"上次成功 {feed.last_success_at[11:16]} UTC · {feed.item_count} 条"
            else:
                state = "尚未抓取"
            prompt.append(f"  · {state}", style="#7dd3fc" if active else ("#ff8a80" if feed.last_error else "#8ea3b8"))
            options.append(Option(prompt, id=feed.id))
            ids.append(feed.id)
        option_list.clear_options()
        if options:
            option_list.add_options(options)
            option_list.highlighted = ids.index(old) if old in ids else 0
        else:
            option_list.add_options([Option("还没有订阅源。把 RSS / Atom 地址粘贴到下面，点「添加并抓取」。", disabled=True)])

    def _error(self, message: str) -> None:
        self.query_one("#feeds-error", Static).update(Text(message, style="#ff7b72"))

    def action_close(self) -> None:
        self.dismiss(True)

    def action_add(self) -> None:
        ctx = _app(self).ctx
        url = self.query_one("#feed_url", Input).value.strip()
        if not url:
            self._error("请先粘贴一个 RSS / Atom 地址。")
            return
        try:
            feed = ctx.service.add_feed(self.board_id, url)
            rss.enqueue_feed_now(ctx.service, feed.id)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self.query_one("#feed_url", Input).value = ""
        self._error("")
        self._reload()
        self.app.kick_generation()
        self.app.notify("订阅源已添加，正在后台抓取…", timeout=3)

    def action_fetch(self) -> None:
        ctx = _app(self).ctx
        feed_id = self._selected_feed_id()
        if feed_id is None:
            self._error("先在列表里选中一个订阅源。")
            return
        try:
            rss.enqueue_feed_now(ctx.service, feed_id)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self._error("")
        self._reload()
        self.app.kick_generation()
        self.app.notify("正在抓取订阅源…", timeout=3)

    def action_delete(self) -> None:
        ctx = _app(self).ctx
        feed_id = self._selected_feed_id()
        if feed_id is None:
            self._error("先在列表里选中一个订阅源。")
            return
        try:
            ctx.service.remove_feed(feed_id)
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        self._error("")
        self._reload()
        self.app.notify("已删除订阅源；已经进入新闻版的帖子会保留。", timeout=3)

    @on(OptionList.OptionSelected, "#feed-list")
    def _feed_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.action_fetch()

    @on(Button.Pressed, "#add_feed")
    def _add_clicked(self) -> None:
        self.action_add()

    @on(Input.Submitted, "#feed_url")
    def _url_submitted(self) -> None:
        self.action_add()

    @on(Button.Pressed, "#fetch_feed")
    def _fetch_clicked(self) -> None:
        self.action_fetch()

    @on(Button.Pressed, "#delete_feed")
    def _delete_clicked(self) -> None:
        self.action_delete()

    @on(Button.Pressed, "#close_feeds")
    def _close_clicked(self) -> None:
        self.action_close()


class EditMeScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "取消", show=False),
        Binding("ctrl+s", "save", "保存", show=False),
    ]

    def compose(self) -> ComposeResult:
        settings = _app(self).ctx.settings()
        with Vertical(classes="dialog dialog-wide"):
            yield Static("编辑我的简介", classes="dialog-title")
            yield Static("「我」是私人群岛里唯一的真人岛民。简介只显示在你的主页，不会放进 AI 提示词。", classes="hint")
            yield TextArea(settings.owner_bio, id="owner_bio", placeholder="写一句自我介绍，或者此刻想对自己说的话……")
            yield Static("", id="me-error", classes="form-error")
            with Horizontal(classes="dialog-buttons"):
                yield Button("保存", variant="primary", id="save")
                yield Button("取消", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#owner_bio", TextArea).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_save(self) -> None:
        ctx = _app(self).ctx
        try:
            settings = ctx.settings()
            settings.owner_bio = self.query_one("#owner_bio", TextArea).text.strip()[:800]
            ctx.save_settings(settings)
        except Exception as exc:  # noqa: BLE001
            self.query_one("#me-error", Static).update(Text(str(exc), style="#ff7b72"))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()
