"""'接着写' for the owner's unfinished draft in a compose box.

This is a direct, one-shot model call: it does not create a post or a job and
never touches the database. The UI appends the returned text to the input.
"""

from __future__ import annotations

import json
from typing import Any

from .contract import loads_json_object


DRAFT_PROMPT_VERSION = "v1"


class DraftContinuationError(RuntimeError):
    pass


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def build_thread_context(service: Any, thread_id: str, reply_to_no: int | None = None) -> str:
    """A short view of the thread for context-aware draft continuation."""
    thread = service.get_thread(thread_id)
    posts = service.list_posts(thread_id)
    if not posts:
        return f"串标题：{thread.title}"
    picked = []
    if reply_to_no is not None:
        target = next((post for post in posts if post.no == reply_to_no), None)
        if target is not None:
            picked.append(target)
    for post in posts[-4:]:
        if post not in picked:
            picked.append(post)
    lines = [f"串标题：{thread.title}"]
    for post in picked[-5:]:
        who = "我" if post.author_kind == "owner" else post.author_code
        target = f"（这一楼是输入框正在回复的对象）" if reply_to_no == post.no else ""
        lines.append(f"No.{post.no} {who}{target}：{_clip(post.body, 260)}")
    return "\n".join(lines)


def build_draft_continue_messages(text: str, *, context: str = "") -> list[dict[str, str]]:
    example = {
        "schema": "island.content/v1",
        "kind": "draft_continue",
        "continuation": "（只写要接在输入框现有文字后面的续写部分）",
    }
    context_block = f"\n【当前串的上下文（只用来理解语境）】\n{context}\n" if context else ""
    user = f"""这是「我」正在发帖输入框里写的一段话（还没发出）。请在它后面**接着往下写**，让「我」继续补充或展开。

【输入框里已有的文字】
{text}
{context_block}
要求：
- 只能续写输入框里还没有的部分；不要重写、引用或总结已有文字。
- 保持「我」的口吻和原有话题，通常续写 1–3 句，约 30–120 字；不要另起炉灶，不要空话和 AI 套话。
- 直接输出可以接在原文后面的正文，不要加引号、前缀、解释或“续写如下”。
- 如果原文已经像一个完整结尾，可以补一句自然的延伸或余味，但不要强行升华。

【输出 JSON】只输出一个对象：
{json.dumps(example, ensure_ascii=False, indent=2)}
字段规则：schema 是 "island.content/v1"，kind 是 "draft_continue"，continuation 是续写的一段话。"""
    return [
        {
            "role": "system",
            "content": "你是「私人群岛」里的写作续写助手。你只负责替「我」接完输入框里的话，不创建新发言，不扮演 AI 岛民。只输出一个合法 JSON 对象。",
        },
        {"role": "user", "content": user},
    ]


def parse_continuation(raw: str) -> str:
    try:
        data = loads_json_object(raw)
    except Exception as exc:  # noqa: BLE001
        raise DraftContinuationError("AI 的续写结果不是有效 JSON，请再试一次。") from exc
    if not isinstance(data, dict) or data.get("kind") != "draft_continue":
        raise DraftContinuationError("AI 返回了不是续写结果的格式，请再试一次。")
    continuation = str(data.get("continuation") or "").strip()
    if not continuation:
        raise DraftContinuationError("AI 这次没有写出续写，请再试一次。")
    return continuation[:4000]


def append_continuation(existing: str, continuation: str) -> str:
    """Join without destroying the owner's existing draft."""
    cont = (continuation or "").strip()
    if not cont:
        return existing
    if not existing:
        return cont
    if existing[-1].isspace() or cont[0].isspace():
        return existing + cont
    if existing[-1].isascii() and existing[-1].isalnum() and cont[0].isascii() and cont[0].isalnum():
        return existing + " " + cont
    return existing + cont


def continue_draft(
    ctx: Any,
    text: str,
    *,
    thread_id: str | None = None,
    reply_to_no: int | None = None,
) -> str:
    if not (text or "").strip():
        raise DraftContinuationError("先在输入框里写几句话，再让 AI 接着写。")
    if len(text) > 8000:
        raise DraftContinuationError("输入框里的文字太长了，先精简一点再续写。")
    if not ctx.ai_ready():
        raise DraftContinuationError("还没有设置 API Key。请先在设置里填好。")
    context = ""
    if thread_id:
        try:
            context = build_thread_context(ctx.service, thread_id, reply_to_no)
        except Exception:  # noqa: BLE001 - context is optional
            context = ""
    messages = build_draft_continue_messages(text, context=context)
    try:
        result = ctx.make_client().complete(messages)
    except Exception as exc:  # noqa: BLE001
        raise DraftContinuationError(str(exc) or "调用 AI 失败。") from exc
    return parse_continuation(result.content)
