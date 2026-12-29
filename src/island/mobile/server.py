"""Small loopback HTTP API for the Capacitor Android frontend.

It reuses the existing IslandService, scheduler, prompts, and generation
runner (the same "backend" as the TUI). No third-party web framework is needed,
so the whole server can run inside Chaquopy's embedded Python.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import shutil
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, unquote, urlsplit

from .. import __version__, drafting
from ..activity import sample_delay_seconds
from ..attachments import ImageError
from ..config import Settings
from ..context import AppContext
from ..llm import LLMError, chat_completions_url
from ..service import BundleError, OWNER_ID, ServiceError
from .secret_store import FileSecretStore
from .worker import MobileWorker


MOBILE_PORT = 8765
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_ORIGIN_PREFIXES = (
    "http://localhost",
    "https://localhost",
    "capacitor://localhost",
    "http://127.0.0.1",
    "https://127.0.0.1",
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _asdict(value: Any) -> dict[str, Any]:
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"Not a dataclass: {type(value)!r}")


def _job_json(job: Any) -> dict[str, Any] | None:
    if job is None:
        return None
    return {
        "id": job.id,
        "kind": job.kind,
        "target_kind": job.target_kind,
        "target_id": job.target_id,
        "status": job.status,
        "attempts": job.attempts,
        "error": job.error,
        "created_at": job.created_at,
        "run_after": job.run_after,
        "finished_at": job.finished_at,
    }


def board_json(board: Any) -> dict[str, Any]:
    return _asdict(board)


def thread_json(thread: Any) -> dict[str, Any]:
    return {
        "id": thread.id,
        "board_id": thread.board_id,
        "board_name": thread.board_name,
        "title": thread.title,
        "hook": thread.hook,
        "author_id": thread.author_id,
        "author_code": thread.author_code,
        "author_kind": thread.author_kind,
        "origin": thread.origin,
        "stage": thread.stage,
        "is_stub": thread.is_stub,
        "initial_generated": thread.initial_generated,
        "created_at": thread.created_at,
        "last_activity_at": thread.last_activity_at,
        "reply_count": thread.reply_count,
        "post_count": thread.post_count,
        "op_body": thread.op_body,
        "owner_involved": thread.owner_involved,
        "style_id": thread.style_id,
        "style_prompt": thread.style_prompt,
        "code": thread.code,
        "op_persona": thread.op_persona,
    }


def image_json(image: Any) -> dict[str, Any]:
    return {
        "id": image.id,
        "filename": image.filename,
        "mime": image.mime,
        "size": image.size,
        "url": f"/api/attachments/{image.id}",
    }


def post_json(post: Any, thread: Any) -> dict[str, Any]:
    return {
        "id": post.id,
        "thread_id": post.thread_id,
        "no": post.no,
        "author_id": post.author_id,
        "author_code": post.author_code,
        "author_kind": post.author_kind,
        "is_op": post.author_id == thread.author_id,
        "body": post.body,
        "reply_to_no": post.reply_to_no,
        "stance": post.stance,
        "created_at": post.created_at,
        "origin": post.origin,
        "quotes": list(post.quotes),
        "edited_at": post.edited_at,
        "images": [image_json(image) for image in post.images],
    }


def state_json(state: Any) -> dict[str, Any]:
    return {
        "running": state.running,
        "due": state.due,
        "waiting": state.waiting,
        "next_due_at": state.next_due_at,
        "failed": _job_json(state.failed),
        "active": state.active,
    }


def report_json(report: Any) -> dict[str, Any]:
    try:
        stats = json.loads(report.stats_json or "{}")
    except ValueError:
        stats = {}
    return {
        "id": report.id,
        "title": report.title,
        "body": report.body,
        "period_start": report.period_start,
        "period_end": report.period_end,
        "scope_board_id": report.scope_board_id,
        "scope_name": report.scope_name,
        "stats": stats,
        "created_at": report.created_at,
        "job_id": report.job_id,
        "code": report.code,
    }


def identity_json(identity: Any) -> dict[str, Any]:
    return _asdict(identity)


def style_json(style: Any) -> dict[str, Any]:
    return _asdict(style)


def feed_json(feed: Any) -> dict[str, Any]:
    return _asdict(feed)


def history_json(item: Any) -> dict[str, Any]:
    return _asdict(item) if is_dataclass(item) else dict(vars(item))


class MobileRuntime:
    def __init__(self, ctx: AppContext, worker: MobileWorker | None = None):
        self.ctx = ctx
        self.worker = worker

    @classmethod
    def create(
        cls,
        home: str | Path,
        *,
        secrets: Any | None = None,
        client_factory: Any | None = None,
        start_worker: bool = True,
        tick_seconds: float = 1.5,
    ) -> "MobileRuntime":
        home_path = Path(home).expanduser().resolve()
        home_path.mkdir(parents=True, exist_ok=True)
        secrets = secrets or FileSecretStore(home_path)
        ctx = AppContext.create(home_path, secrets=secrets, client_factory=client_factory)
        worker = MobileWorker(ctx, tick_seconds=tick_seconds) if start_worker else None
        runtime = cls(ctx, worker)
        if worker is not None:
            worker.start()
        return runtime

    def wake(self) -> None:
        if self.worker is not None:
            self.worker.wake()


class MobileAPI:
    def __init__(self, runtime: MobileRuntime):
        self.runtime = runtime

    @property
    def ctx(self) -> AppContext:
        return self.runtime.ctx

    @property
    def service(self) -> Any:
        return self.ctx.service

    def wake(self) -> None:
        self.runtime.wake()

    # ------------------------------------------------------------------ dispatch

    def handle(
        self,
        method: str,
        parts: list[str],
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        try:
            return self._dispatch(method.upper(), parts, query, body)
        except ApiError as exc:
            return exc.status, {"error": exc.message}
        except (ServiceError, ImageError, BundleError, LLMError, ValueError) as exc:
            return 400, {"error": str(exc)}
        except KeyError as exc:
            return 400, {"error": f"缺少字段：{exc.args[0] if exc.args else exc}"}
        except Exception as exc:  # noqa: BLE001 - JSON error boundary
            traceback.print_exc()
            return 500, {"error": f"移动端后端内部错误：{exc}"}

    def _dispatch(
        self,
        method: str,
        parts: list[str],
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if not parts:
            raise ApiError(404, "接口不存在。")
        resource, rest = parts[0], parts[1:]
        if resource == "health" and method == "GET":
            return 200, self._health()
        if resource == "lookup" and method == "GET":
            code = (query.get("code", [""])[0] or "").strip().upper()
            try:
                thread = self.service.get_thread_by_code(code)
            except ServiceError:
                try:
                    report = self.service.get_report_by_code(code)
                except ServiceError as exc:
                    raise ApiError(404, f"找不到串号或周报号 {code}。") from exc
                return 200, {"kind": "report", "report": report_json(report)}
            return 200, {"kind": "thread", "thread": thread_json(thread)}
        if resource == "draft_continue" and method == "POST":
            return 200, self._draft_continue(body)
        if resource == "boards":
            return self._boards(method, rest, body)
        if resource == "feeds":
            return self._feeds(method, rest)
        if resource == "threads":
            return self._threads(method, rest, body)
        if resource == "posts":
            return self._posts(method, rest, body)
        if resource == "identities":
            return self._identities(method, rest)
        if resource == "styles":
            return self._styles(method, rest, body)
        if resource == "reports":
            return self._reports(method, query, body)
        if resource == "settings":
            return self._settings(method, body)
        if resource == "me" and method == "GET":
            return 200, self._me()
        raise ApiError(404, "接口不存在。")

    # ------------------------------------------------------------------ health/settings

    def _health(self) -> dict[str, Any]:
        settings = self.ctx.settings()
        return {
            "ok": True,
            "version": __version__,
            "has_key": self.ctx.ai_ready(),
            "model": settings.model,
            "base_url": settings.base_url,
            "home": str(self.ctx.home),
        }

    def _settings(self, method: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            return 200, self._settings_payload()
        if method == "PUT":
            current = self.ctx.settings()
            data = asdict(current)
            if "base_url" in body:
                base_url = str(body["base_url"] or "").strip()
                if not base_url:
                    raise ApiError(400, "接口地址不能为空。")
                try:
                    chat_completions_url(base_url)
                except LLMError as exc:
                    raise ApiError(400, str(exc)) from exc
                data["base_url"] = base_url
            if "model" in body:
                model = str(body["model"] or "").strip()
                if not model:
                    raise ApiError(400, "模型名不能为空。")
                data["model"] = model[:200]
            for key in ("auto_reply_enabled", "auto_stub_enabled", "warm_stub_enabled"):
                if key in body:
                    if not isinstance(body[key], bool):
                        raise ApiError(400, f"{key} 必须是 true/false。")
                    data[key] = body[key]
            numeric = {
                "auto_reply_avg_minutes": (0.0, 1440.0, float),
                "warm_stub_probability": (0.0, 1.0, float),
                "stub_target": (0, 8, int),
                "stub_fill_interval_minutes": (1, 1440, int),
                "rss_poll_minutes": (5, 1440, int),
            }
            for key, (low, high, cast) in numeric.items():
                if key in body:
                    raw = body[key]
                    if isinstance(raw, bool):
                        raise ApiError(400, f"{key} 必须是数字。")
                    try:
                        value = cast(float(raw))
                    except (TypeError, ValueError) as exc:
                        raise ApiError(400, f"{key} 必须是数字。") from exc
                    data[key] = max(low, min(high, value))
            if "owner_bio" in body:
                data["owner_bio"] = str(body["owner_bio"] or "").strip()[:800]
            if "weekly_report_template" in body:
                raw_template = body["weekly_report_template"]
                if raw_template is not None and not isinstance(raw_template, str):
                    raise ApiError(400, "weekly_report_template 必须是文字。")
                template = str(raw_template or "").strip()
                if len(template) > 6000:
                    raise ApiError(400, "周报模板提示词最多 6000 个字。")
                data["weekly_report_template"] = template
            api_key = body.get("api_key")
            if isinstance(api_key, str) and api_key.strip():
                if len(api_key.strip()) > 4096:
                    raise ApiError(400, "API Key 太长了。")
                self.ctx.secrets.set_api_key(api_key.strip())
            self.ctx.save_settings(Settings(**data))
            self.wake()
            return 200, self._settings_payload()
        raise ApiError(405, "不支持的请求方法。")

    def _settings_payload(self) -> dict[str, Any]:
        settings = self.ctx.settings()
        return {
            "settings": asdict(settings),
            "has_key": self.ctx.ai_ready(),
            "secret_store": self.ctx.secrets.describe(),
            "version": __version__,
        }

    # ------------------------------------------------------------------ boards

    def _boards(
        self, method: str, rest: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        if not rest:
            if method == "GET":
                return 200, {"boards": [board_json(board) for board in self.service.list_boards()]}
            if method == "POST":
                board = self.service.create_board(str(body.get("name") or ""), str(body.get("brief") or ""))
                return 201, {"board": board_json(board)}
            raise ApiError(405, "不支持的请求方法。")
        board_id = rest[0]
        if len(rest) == 1:
            if method == "GET":
                board = self.service.get_board(board_id)
                return 200, {
                    "board": board_json(board),
                    "threads": [thread_json(t) for t in self.service.list_threads(board_id)],
                    "feeds": [feed_json(f) for f in self.service.list_feeds(board_id)],
                }
            if method == "PUT":
                board = self.service.get_board(board_id)
                prompt = body["system_prompt"] if "system_prompt" in body else None
                updated = self.service.update_board(
                    board_id,
                    name=str(body.get("name", board.name)),
                    brief=str(body.get("brief", board.brief)),
                    system_prompt=prompt if prompt is None else str(prompt),
                )
                return 200, {"board": board_json(updated)}
            if method == "DELETE":
                stats = self.service.delete_board(board_id)
                return 200, {"ok": True, "stats": stats}
            raise ApiError(405, "不支持的请求方法。")
        action = rest[1]
        if method == "GET" and action == "threads":
            return 200, {"threads": [thread_json(t) for t in self.service.list_threads(board_id)]}
        if method != "POST":
            raise ApiError(405, "不支持的请求方法。")
        if action == "ideas":
            count = int(body.get("count") or 2)
            count = max(1, min(3, count))
            job_id = self.service.enqueue_stub_ideas(board_id, count)
            self.wake()
            return 200, {"job_id": job_id}
        if action == "report":
            job_id = self.service.request_weekly_report(board_id)
            self.wake()
            return 200, {"job_id": job_id}
        if action == "prompt":
            job_id = self.service.request_board_prompt(board_id, force=bool(body.get("force", True)))
            self.wake()
            return 200, {"job_id": job_id}
        if action == "feeds":
            feed = self.service.add_feed(board_id, str(body.get("url") or ""))
            self.wake()
            return 201, {"feed": feed_json(feed)}
        if action == "merge":
            other_id = str(body.get("other_id") or "")
            new_name = str(body.get("new_name") or "").strip()
            new_brief = str(body.get("new_brief") or "").strip()
            if not other_id:
                raise ApiError(400, "请选择要合并的另一个版块。")
            keep = body.get("keep_thread_ids")
            if keep is None:
                keep = [
                    t.id
                    for t in self.service.list_threads(board_id) + self.service.list_threads(other_id)
                    if t.owner_involved
                ]
            if not isinstance(keep, list):
                raise ApiError(400, "keep_thread_ids 必须是列表。")
            merged = self.service.merge_boards(
                board_id,
                other_id,
                new_name=new_name,
                new_brief=new_brief,
                keep_thread_ids=[str(item) for item in keep],
            )
            return 201, {"board": board_json(merged)}
        raise ApiError(404, "接口不存在。")

    def _feeds(self, method: str, rest: list[str]) -> tuple[int, dict[str, Any]]:
        if len(rest) != 1 or method != "DELETE":
            raise ApiError(405 if rest else 404, "不支持的请求方法。")
        self.service.remove_feed(rest[0])
        return 200, {"ok": True}

    # ------------------------------------------------------------------ threads

    def _threads(
        self, method: str, rest: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        if not rest:
            if method != "POST":
                raise ApiError(405, "不支持的请求方法。")
            board_id = str(body.get("board_id") or "")
            title = str(body.get("title") or "")
            text = str(body.get("body") or "")
            with self._image_file(body) as image_path:
                thread_id = self.service.create_thread(
                    board_id, title, text, image_path=image_path
                )
            return 201, {"thread_id": thread_id}
        thread_id = rest[0]
        if len(rest) == 1:
            if method == "GET":
                return 200, self._thread_payload(thread_id)
            if method == "DELETE":
                self.service.delete_thread(thread_id)
                return 200, {"ok": True}
            raise ApiError(405, "不支持的请求方法。")
        action = rest[1]
        if method == "GET" and action == "identities":
            return 200, {
                "identities": [identity_json(i) for i in self.service.list_identities_in_thread(thread_id)]
            }
        if method == "GET" and action == "state":
            return 200, {"state": state_json(self.service.thread_job_state(thread_id))}
        if method != "POST" and action != "style":
            raise ApiError(405, "不支持的请求方法。")
        if action == "reply":
            body_text = str(body.get("body") or "")
            reply_to = body.get("reply_to_no")
            reply_to_no = int(reply_to) if reply_to not in (None, "") else None
            with self._image_file(body) as image_path:
                settings = self.ctx.settings()
                auto = self.ctx.ai_ready() and settings.auto_reply_enabled
                delay = sample_delay_seconds(settings.auto_reply_avg_minutes) if auto else 0.0
                no = self.service.add_owner_reply(
                    thread_id,
                    body_text,
                    auto_generate=auto,
                    delay_seconds=delay,
                    reply_to_no=reply_to_no,
                    image_path=image_path,
                )
            if auto:
                self.wake()
            return 201, {"no": no}
        if action == "summon":
            job_id = self.service.request_manual_summon(thread_id, body.get("count"))
            self.wake()
            return 200, {"job_id": job_id}
        if action == "speaker_continue":
            job_id = self.service.request_speaker_continue(thread_id, body.get("post_no"))
            self.wake()
            return 200, {"job_id": job_id}
        if action == "retry":
            job_id = self.service.retry_last_failed(thread_id)
            self.wake()
            return 200, {"job_id": job_id}
        if action == "op_continue":
            job_id = self.service.request_op_continue(thread_id)
            self.wake()
            return 200, {"job_id": job_id}
        if action == "style":
            self.service.set_thread_style(
                thread_id,
                str(body.get("style_id") or ""),
                str(body.get("style_prompt") or ""),
            )
            return 200, {"thread": thread_json(self.service.get_thread(thread_id))}
        raise ApiError(404, "接口不存在。")

    def _thread_payload(self, thread_id: str) -> dict[str, Any]:
        self.service.record_visit(thread_id)
        self._ensure_on_open(thread_id)
        thread = self.service.get_thread(thread_id)
        posts = self.service.list_posts(thread_id)
        state = self.service.thread_job_state(thread_id)
        settings = self.ctx.settings()
        return {
            "thread": thread_json(thread),
            "posts": [post_json(post, thread) for post in posts],
            "state": state_json(state),
            "ai_ready": self.ctx.ai_ready(),
            "auto_reply_enabled": settings.auto_reply_enabled,
            "cast": [_asdict(member) for member in self.service.list_thread_cast(thread_id)],
        }

    def _draft_continue(self, body: dict[str, Any]) -> dict[str, Any]:
        thread_id = str(body.get("thread_id") or "").strip() or None
        raw_reply_to = body.get("reply_to_no")
        try:
            reply_to_no = int(raw_reply_to) if raw_reply_to not in (None, "") else None
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "reply_to_no 必须是楼号。") from exc
        try:
            continuation = drafting.continue_draft(
                self.ctx,
                str(body.get("text") or ""),
                thread_id=thread_id,
                reply_to_no=reply_to_no,
            )
        except drafting.DraftContinuationError as exc:
            raise ApiError(400, str(exc)) from exc
        return {"continuation": continuation}

    def _ensure_on_open(self, thread_id: str) -> None:
        thread = self.service.get_thread(thread_id)
        if thread.is_stub:
            if self.service.ensure_open(thread_id):
                self.wake()
            return
        if int(thread.initial_generated) != 0 or not self.ctx.ai_ready():
            return
        settings = self.ctx.settings()
        if thread.origin == "rss":
            delay = 0.0
        elif settings.auto_reply_enabled:
            delay = sample_delay_seconds(settings.auto_reply_avg_minutes)
        else:
            return
        if self.service.ensure_open(thread_id, initial_delay_seconds=delay):
            self.wake()

    # ------------------------------------------------------------------ posts/identities

    def _posts(
        self, method: str, rest: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        if len(rest) != 1:
            raise ApiError(404, "接口不存在。")
        post_id = rest[0]
        if method == "PUT":
            thread_id = self.service.edit_post(post_id, str(body.get("body") or ""))
            return 200, {"thread_id": thread_id}
        if method == "DELETE":
            thread_id = self.service.delete_post(post_id)
            return 200, {"thread_id": thread_id}
        raise ApiError(405, "不支持的请求方法。")

    def _identities(self, method: str, rest: list[str]) -> tuple[int, dict[str, Any]]:
        if not rest:
            raise ApiError(404, "接口不存在。")
        identity_id = rest[0]
        if len(rest) == 1 and method == "GET":
            identity = self.service.get_identity(identity_id)
            return 200, {
                "identity": identity_json(identity),
                "history": [history_json(item) for item in self.service.get_history(identity_id)],
            }
        if len(rest) == 2 and rest[1] == "promote" and method == "POST":
            self.service.promote_identity(identity_id)
            return 200, {"identity": identity_json(self.service.get_identity(identity_id))}
        raise ApiError(404, "接口不存在。")

    # ------------------------------------------------------------------ styles

    def _styles(
        self, method: str, rest: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        if not rest:
            if method == "GET":
                return 200, {"styles": [style_json(s) for s in self.service.list_styles()]}
            if method == "POST":
                style = self.service.create_style(
                    str(body.get("name") or ""), str(body.get("instructions") or "")
                )
                return 201, {"style": style_json(style)}
            raise ApiError(405, "不支持的请求方法。")
        style_id = rest[0]
        if len(rest) == 1:
            if method == "PUT":
                self.service.update_style(
                    style_id,
                    str(body.get("name") or ""),
                    str(body.get("instructions") or ""),
                )
                return 200, {"style": style_json(self.service.get_style(style_id))}
            if method == "DELETE":
                self.service.delete_style(style_id)
                return 200, {"ok": True}
            raise ApiError(405, "不支持的请求方法。")
        if len(rest) == 2 and rest[1] == "default" and method == "POST":
            self.service.set_default_style(style_id)
            return 200, {"ok": True}
        raise ApiError(404, "接口不存在。")

    # ------------------------------------------------------------------ reports

    def _reports(
        self, method: str, query: dict[str, list[str]], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            board_id = query.get("board_id", [None])[0] or None
            reports = self.service.list_reports(board_id)
            target = board_id or "global"
            jobs = [
                job
                for job in self.service.jobs_for_target(target, limit=20)
                if job.kind == "weekly_report"
            ]
            scope_name = "全岛"
            if board_id:
                try:
                    scope_name = self.service.get_board(board_id).name
                except ServiceError:
                    scope_name = "版块"
            return 200, {
                "reports": [report_json(report) for report in reports],
                "job": _job_json(jobs[0]) if jobs else None,
                "scope": {"board_id": board_id, "name": scope_name},
            }
        if method == "POST":
            board_id = body.get("board_id") or None
            days = int(body.get("days") or 7)
            job_id = self.service.request_weekly_report(board_id, days=days)
            self.wake()
            return 200, {"job_id": job_id}
        raise ApiError(405, "不支持的请求方法。")

    # ------------------------------------------------------------------ me

    def _me(self) -> dict[str, Any]:
        identity = self.service.get_identity(OWNER_ID)
        return {
            "identity": identity_json(identity),
            "stats": self.service.my_stats(),
            "threads": [thread_json(t) for t in self.service.list_my_threads(120)],
            "replies": [history_json(item) for item in self.service.list_my_replies(120)],
            "history": [history_json(item) for item in self.service.get_visit_history(60)],
            "health": self._health(),
            "owner_bio": self.ctx.settings().owner_bio,
        }

    # ------------------------------------------------------------------ image upload

    @contextmanager
    def _image_file(self, body: dict[str, Any]) -> Iterator[str | None]:
        if not body.get("image_base64"):
            yield None
            return
        encoded = str(body["image_base64"])
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ApiError(400, "图片数据格式不正确。") from exc
        if len(raw) > MAX_IMAGE_BYTES:
            raise ApiError(400, "图片太大了，单张最多 8MB。")
        filename = Path(str(body.get("image_filename") or "upload.png")).name or "upload.png"
        tmp_root = self.ctx.home / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="upload-", dir=str(tmp_root)))
        path = folder / filename[:160]
        try:
            path.write_bytes(raw)
            yield str(path)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------------- HTTP server


class IslandRequestHandler(BaseHTTPRequestHandler):
    server_version = "IslandMobile/" + __version__

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # Keep logcat readable: only errors are interesting.
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("mobile http: " + (fmt % args) + "\n")

    def _cors_origin(self) -> str | None:
        origin = self.headers.get("Origin")
        if not origin:
            return "*"
        if any(origin.startswith(prefix) for prefix in ALLOWED_ORIGIN_PREFIXES):
            return origin
        return None

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(data)

    def _send_cors_preflight(self) -> None:
        origin = self._cors_origin()
        self.send_response(204 if origin else 403)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError(400, "Content-Length 不正确。") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiError(413, "请求体太大了。")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "请求体不是有效的 JSON。") from exc
        if not isinstance(value, dict):
            raise ApiError(400, "请求体必须是一个 JSON 对象。")
        return value

    def _handle(self, method: str) -> None:
        try:
            origin = self.headers.get("Origin")
            if origin and self._cors_origin() is None:
                self._send_json(403, {"error": "不接受的 Origin。"})
                return
            parsed = urlsplit(self.path)
            parts = [unquote(part) for part in parsed.path.split("/") if part]
            if not parts or parts[0] != "api":
                self._send_json(404, {"error": "接口不存在。"})
                return
            query = parse_qs(parsed.query)
            if method == "GET" and len(parts) == 3 and parts[1] == "attachments":
                self._send_attachment(parts[2])
                return
            body = self._read_json() if method in ("POST", "PUT", "PATCH") else {}
            status, payload = self.server.api.handle(method, parts[1:], query, body)  # type: ignore[attr-defined]
            self._send_json(status, payload)
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_json(500, {"error": f"移动端后端内部错误：{exc}"})

    def _send_attachment(self, attachment_id: str) -> None:
        runtime: MobileRuntime = self.server.runtime  # type: ignore[attr-defined]
        with runtime.ctx.db.read() as conn:
            row = conn.execute(
                "SELECT stored_name, mime, filename FROM attachments WHERE id = ?", (attachment_id,)
            ).fetchone()
        if row is None:
            self._send_json(404, {"error": "找不到这张图片。"})
            return
        path = runtime.ctx.home / "images" / row["stored_name"]
        try:
            data = path.read_bytes()
        except OSError:
            self._send_json(404, {"error": "图片文件不存在。"})
            return
        self.send_response(200)
        self.send_header("Content-Type", row["mime"])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_cors_preflight()

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")


class IslandHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], runtime: MobileRuntime):
        self.runtime = runtime
        self.api = MobileAPI(runtime)
        super().__init__(address, IslandRequestHandler)


def make_server(
    runtime: MobileRuntime, host: str = "127.0.0.1", port: int = MOBILE_PORT
) -> IslandHTTPServer:
    return IslandHTTPServer((host, port), runtime)


_ANDROID_SERVER: IslandHTTPServer | None = None
_ANDROID_RUNTIME: MobileRuntime | None = None


def start_android(home_dir: str, port: int = MOBILE_PORT) -> int:
    """Entry called from Chaquopy/MainActivity. Starts the API + worker in-process."""
    global _ANDROID_SERVER, _ANDROID_RUNTIME
    if _ANDROID_SERVER is not None:
        return _ANDROID_SERVER.server_address[1]
    _ANDROID_RUNTIME = MobileRuntime.create(Path(home_dir))
    _ANDROID_SERVER = make_server(_ANDROID_RUNTIME, port=port)
    threading.Thread(
        target=_ANDROID_SERVER.serve_forever,
        name="island-mobile-http",
        daemon=True,
    ).start()
    print(f"island mobile backend listening on http://127.0.0.1:{port}")
    return port


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="私人群岛 mobile loopback API")
    parser.add_argument("--home", default=None, help="data directory (default: ./.tmp/mobile-home)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=MOBILE_PORT)
    parser.add_argument("--no-worker", action="store_true", help="disable background worker (for API tests)")
    parser.add_argument("--tick-seconds", type=float, default=1.5)
    args = parser.parse_args(argv)
    home = Path(args.home) if args.home else Path(".tmp") / "mobile-home"
    runtime = MobileRuntime.create(
        home, start_worker=not args.no_worker, tick_seconds=args.tick_seconds
    )
    server = make_server(runtime, args.host, args.port)
    print(f"mobile API: http://{args.host}:{args.port}  data: {runtime.ctx.home}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        if runtime.worker is not None:
            runtime.worker.stop()


if __name__ == "__main__":
    main()
