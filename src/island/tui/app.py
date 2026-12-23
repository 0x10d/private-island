from __future__ import annotations

import asyncio
import inspect
import random

from textual.app import App

from .. import activity
from ..context import AppContext
from ..generation import GenerationRunner
from ..models import Job
from .modals import SetupScreen
from .screens import BoardsScreen


CSS = """
Screen {
    background: #0a1017;
    color: #d6e0ea;
    layout: vertical;
}
Static {
    height: auto;
}
Footer {
    background: #0e1721;
    color: #8196ab;
}
.topbar {
    height: auto;
    padding: 1 2;
    background: #101a25;
    border-bottom: solid #223246;
}
.statusline {
    height: auto;
    padding: 0 2;
    color: #8ea3b8;
    background: #0a1017;
}
OptionList {
    background: #0e1721;
    border: round #26394d;
    padding: 0 1;
    color: #d6e0ea;
}
OptionList:focus {
    border: round #4c86a8;
}
OptionList > .option-list--option-highlighted {
    background: #1d3448;
    color: #ffffff;
}
#board-list {
    height: 1fr;
    margin: 1 2;
}
#thread-list {
    height: 1fr;
    margin: 1 2;
    background: #0c141d;
    border: round #26394d;
    padding: 0 1;
}
#thread-list > .thread-card {
    height: auto;
    padding: 1 2;
    margin-bottom: 1;
    background: #0e1722;
    border-left: thick #243c50;
}
#thread-list > .thread-card.-highlight {
    background: #17304a;
    border-left: thick #6fb5dd;
}
.thread-title, .thread-preview, .thread-meta {
    height: auto;
}
.thread-preview {
    color: #a3b5c8;
}
.thread-meta {
    color: #748da4;
}
.guide {
    height: auto;
    margin: 0 2;
    padding: 0 2;
    background: #0d1824;
    border-left: thick #2a4a60;
    color: #8ea3b8;
}
#me-list {
    height: 1fr;
    margin: 1 2;
}
#report-list {
    height: 8;
    margin: 0 2;
    background: #0c141d;
    border: round #26394d;
    padding: 0 1;
}
#report-body {
    height: 1fr;
    margin: 1 2 0 2;
    padding: 0;
    background: #0c141d;
    border: round #26394d;
}
.report-text {
    height: auto;
    padding: 1 2;
    color: #d7e1eb;
}
#people-list {
    height: auto;
    max-height: 16;
    margin-top: 1;
}
#feed-list {
    height: auto;
    max-height: 10;
    margin-top: 1;
}
#posts {
    height: 1fr;
    padding: 0;
    background: #0a1017;
    border: none;
}
.post {
    height: auto;
    margin: 0 1 1 1;
    padding: 1 2;
    background: #0d1621;
    border-left: thick #244055;
}
#posts > .post.-highlight {
    background: #17304a;
    border-left: thick #6fb5dd;
}
#posts > .post.-hovered {
    background: #132331;
}
.post-meta {
    height: auto;
}
.post-refs {
    height: auto;
    color: #6f8aa3;
}
.post-body {
    height: auto;
    color: #d7e1eb;
    margin-top: 0;
}
.post-image {
    height: auto;
    color: #a9c7df;
    margin-top: 0;
}
.empty {
    height: auto;
    padding: 2 3;
    color: #8196ab;
}
#gen-status {
    height: auto;
    min-height: 1;
    padding: 0 2;
    background: #0a1017;
}
.profile-body {
    height: auto;
    padding: 1 2;
    color: #d3dfe9;
}
.history-item {
    height: auto;
    margin: 0 2 1 2;
    padding: 1 2;
    background: #0e1722;
    border-left: thick #244055;
}
SetupScreen, NewBoardScreen, NewThreadScreen, ReplyScreen, PeoplePickerScreen, EditProfileScreen, ActivitySettingsScreen, BoardSettingsScreen, FeedsScreen, EditMeScreen, ActionMenuScreen, ConfirmScreen, EditPostScreen, ThreadStyleScreen, EditStyleScreen, StyleManagerScreen, MergeBoardsScreen {
    align: center middle;
    background: #05090e 84%;
}
.dialog {
    width: 84;
    max-width: 95%;
    height: auto;
    max-height: 92%;
    background: #111b27;
    border: round #3b5168;
    padding: 1 2;
}
.dialog-wide {
    width: 90%;
    max-width: 112;
    height: auto;
}
.dialog-confirm {
    width: 78;
}
.dialog-menu {
    width: 86;
}
.dialog-style {
    width: 90%;
    max-width: 112;
    height: 92%;
}
.dialog-style-manager {
    width: 90%;
    max-width: 112;
    height: 85%;
}
.dialog-merge {
    width: 90%;
    max-width: 112;
}
.dialog-tall {
    width: 90%;
    max-width: 112;
    height: 90%;
}
.dialog-title {
    text-style: bold;
    color: #eef5fc;
    margin-bottom: 1;
}
.hint {
    color: #8fa3b8;
    height: auto;
    margin-bottom: 1;
}
Label {
    color: #9fb3c8;
    height: auto;
    margin-top: 1;
}
.dialog Input {
    width: 100%;
    background: #0b131c;
    border: tall #2c3f53;
}
.dialog TextArea {
    height: 8;
    background: #0b131c;
    border: tall #2c3f53;
}
.dialog-tall TextArea {
    height: 4;
}
#system_prompt {
    height: 12;
}
#board_brief {
    height: 3;
}
#edit_post_body {
    height: 12;
}
#thread_style_prompt {
    height: 4;
}
#thread-style-list {
    height: auto;
    max-height: 12;
}
#style-list {
    height: 1fr;
}
#action-list {
    height: auto;
    max-height: 16;
}
#merge-list {
    height: 1fr;
}
#merge_brief {
    height: 3;
}
.confirm-message {
    height: auto;
    color: #cbd8e5;
}
#rhythm-scroll, #board-settings-scroll {
    height: 1fr;
}
#new-thread-scroll {
    height: 1fr;
}
.dialog Switch {
    height: 3;
    width: auto;
}
.form-error {
    height: 2;
    color: #ff7b72;
    margin-top: 1;
}
.dialog-buttons {
    height: auto;
    align-horizontal: right;
    margin-top: 1;
}
"""


class IslandApp(App):
    TITLE = "私人群岛"
    SUB_TITLE = "私人 AI 论坛"
    CSS = CSS

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self._gen_running = False
        self._rng = random.Random()

    def on_mount(self) -> None:
        self.push_screen(BoardsScreen())
        self.call_after_refresh(self._startup)
        self.set_interval(2.0, self._scheduler_tick)

    def _startup(self) -> None:
        self._scheduler_tick()
        if not self.ctx.ai_ready():
            self.open_settings()

    def open_settings(self) -> None:
        if isinstance(self.screen, SetupScreen):
            return
        self.push_screen(SetupScreen(), self._after_settings_closed)

    def _after_settings_closed(self, saved: bool | None) -> None:
        if saved:
            self.notify("API 设置已保存。", timeout=2)
        self.refresh_screens()
        self._scheduler_tick()

    def after_activity_settings(self) -> None:
        """Called after the rhythm/settings dialog is dismissed."""
        self._scheduler_tick()
        self.refresh_screens()

    # ----------------------------------------------------------------- rhythm

    def _scheduler_tick(self) -> None:
        """Cheap periodic check: top up drafts, poll feeds, wake due jobs."""
        try:
            settings = self.ctx.settings()
            result = activity.scheduler_tick(
                self.ctx.service,
                settings,
                rng=self._rng,
                ai_ready=self.ctx.ai_ready(),
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"scheduler tick failed: {exc}")
            return
        if result.queued:
            self.refresh_screens()
        if result.queued or self.ctx.service.has_due_jobs():
            self.kick_generation()

    # ---------------------------------------------------------- refresh fan-out

    def refresh_screens(self) -> None:
        for screen in list(self.screen_stack):
            callback = getattr(screen, "refresh_data", None)
            if callback is None:
                continue
            try:
                result = callback()
                if inspect.isawaitable(result):
                    asyncio.create_task(result)
            except Exception as exc:  # noqa: BLE001
                self.log(f"refresh scheduling failed: {exc}")

    # ------------------------------------------------------------- background AI

    def kick_generation(self) -> None:
        if self._gen_running:
            return
        if not self.ctx.service.has_due_jobs():
            return
        self._gen_running = True
        self.run_worker(
            self._generation_loop,
            thread=True,
            group="island-generation",
            description="AI 岛民生成",
        )

    def _notify_refresh_from_thread(self) -> None:
        try:
            self.call_from_thread(self.refresh_screens)
        except Exception:  # noqa: BLE001 - app may be shutting down
            pass

    def _generation_loop(self) -> None:
        """Runs in a worker thread. SQLite connections are per call, so safe."""
        current_job: Job | None = None
        try:
            while True:
                current_job = self.ctx.service.claim_next_job()
                if current_job is None:
                    break
                self._notify_refresh_from_thread()
                if current_job.kind == "rss_fetch":
                    from ..rss import run_feed_fetch_job

                    run_feed_fetch_job(self.ctx.service, current_job)
                else:
                    try:
                        client = self.ctx.make_client()
                    except Exception as exc:  # noqa: BLE001
                        self.ctx.service.fail_job(current_job.id, str(exc) or exc.__class__.__name__)
                    else:
                        GenerationRunner(self.ctx.service, client).run(current_job)
                current_job = None
                self._notify_refresh_from_thread()
        except Exception as exc:  # noqa: BLE001
            if current_job is not None:
                try:
                    self.ctx.service.fail_job(current_job.id, f"生成后台出错：{exc}")
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.call_from_thread(
                    self.notify,
                    f"生成后台出错：{exc}",
                    severity="error",
                    timeout=6,
                )
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                self.call_from_thread(self._generation_finished)
            except Exception:  # noqa: BLE001 - app may be shutting down
                pass

    def _generation_finished(self) -> None:
        self._gen_running = False
        self.refresh_screens()
        if self.ctx.service.has_due_jobs():
            self.kick_generation()
