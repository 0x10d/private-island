from __future__ import annotations

import json
from typing import Any, Callable


class FakeLLM:
    """A scripted provider: no network, no API key needed."""

    model = "fake-model"

    def __init__(self, responses: list[Any] | None = None):
        self.responses = list(responses or [])
        self.calls: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]]):
        from island.llm import ChatResult

        self.calls.append(messages)
        if not self.responses:
            raise AssertionError("FakeLLM ran out of scripted responses")
        response = self.responses.pop(0)
        if callable(response):
            response = response(messages)
        if isinstance(response, BaseException):
            raise response
        content = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
        return ChatResult(content=content, usage={"prompt_tokens": 10, "completion_tokens": 20})


def replies_bundle(thread_id: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if items is None:
        items = [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "quotes": ["no:1"],
                "body": "所以你说的重点是哪一个？",
                "stance": "追问",
                "reason": "追问让话题具体。",
            },
            {
                "ref": "r2",
                "as": {"type": "new"},
                "reply_to": "r1",
                "body": "我觉得是那个界面气质。",
                "stance": "附和",
                "reason": "给出自己的判断。",
            },
        ]
    return {"schema": "island.content/v1", "kind": "replies", "thread": thread_id, "items": items}


def stub_bundle(board_slug: str, count: int = 2) -> dict[str, Any]:
    items = [
        {"title": f"草稿标题 {i}", "hook": f"一句引子 {i}"}
        for i in range(1, count + 1)
    ]
    return {
        "schema": "island.content/v1",
        "kind": "thread_stub",
        "board": board_slug,
        "items": items,
    }


def open_bundle(thread_id: str, resident_code: str | None = None) -> dict[str, Any]:
    return {
        "schema": "island.content/v1",
        "kind": "thread_open",
        "thread": thread_id,
        "as": {"type": "new"},
        "body": "这是被点开之后生成的一楼正文。",
        "replies": [
            {
                "ref": "r1",
                "as": {"type": "resident", "code": resident_code} if resident_code else {"type": "new"},
                "reply_to": "op",
                "quotes": ["op"],
                "body": "一楼这个说法有点意思。",
                "stance": "补充",
            },
            {
                "ref": "r2",
                "as": {"type": "new"},
                "reply_to": "r1",
                "body": "具体是哪一部分呢？",
                "stance": "追问",
            },
        ],
    }


class SmartFakeLLM:
    """Enough of a fake model to drive the TUI end-to-end in tests."""

    model = "fake-model"

    def __init__(self, resident_code: str | None = None):
        self.calls: list[list[dict[str, str]]] = []
        self.resident_code = resident_code

    def complete(self, messages: list[dict[str, object]]):
        import re

        from island.llm import ChatResult

        self.calls.append(messages)
        def message_text(message: dict[str, object]) -> str:
            content = message.get("content")
            if isinstance(content, list):
                return "\n".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            return str(content or "")

        joined = "\n".join(message_text(message) for message in messages)
        thread_id = ""
        match = re.search(r"thread 必须是 \"(th_[0-9a-f]+)\"", joined)
        if match:
            thread_id = match.group(1)
        if 'kind 是 "draft_continue"' in joined:
            payload = {
                "schema": "island.content/v1",
                "kind": "draft_continue",
                "continuation": "接着刚才写到的地方，再补一句具体的话。",
            }
        elif 'kind 是 "board_prompt"' in joined:
            board = re.search(r'board 必须是 "([^"]+)"', joined)
            payload = {
                "schema": "island.content/v1",
                "kind": "board_prompt",
                "board": board.group(1) if board else "general",
                "system_prompt": (
                    "这里是一个认真又松弛的匿名讨论版块。岛民会围绕版块主题提出具体问题、"
                    "分享真实经验、互相追问和补充细节；语气自然，不写空泛总结，不装成专家，"
                    "不要每条都赞同，也可以适度玩梗或歪楼。"
                ),
            }
        elif "kind\": \"thread_stub\"" in joined or "kind 是 \"thread_stub\"" in joined:
            board = re.search(r'board 必须是 "([^"]+)"', joined)
            payload = stub_bundle(board.group(1) if board else "general", 2)
        elif "有一张草稿串被点开了" in joined:
            payload = open_bundle(thread_id, self.resident_code)
        elif 'kind 是 "op_continue"' in joined:
            payload = {
                "schema": "island.content/v1",
                "kind": "op_continue",
                "thread": thread_id,
                "body": "楼主接着上回继续写：这一次先把昨晚没说完的细节补上，再往下推一步。",
                "persona": "同一个谨慎而好奇的写作者，喜欢从具体细节切入，关注日常里的反常之处。",
            }
        elif "接着你在 No." in joined and "as 必须是" in joined:
            as_match = re.search(r'as 必须是 (\{[^\n]+\})，reply_to 必须是 "no:(\d+)"', joined)
            assert as_match, "speaker_continue prompt missing fixed as/reply_to"
            payload = replies_bundle(
                thread_id,
                [
                    {
                        "ref": "r1",
                        "as": json.loads(as_match.group(1)),
                        "reply_to": f"no:{as_match.group(2)}",
                        "body": "我又接着上一条补充了一点：刚才没说完的那部分，还有另一面。",
                        "stance": "补充",
                        "reason": "接着自己的话继续讲。",
                        "memory": "同一个会接着自己话往下写的人。",
                    }
                ],
            )
        elif 'kind 是 "weekly_report"' in joined:
            codes: list[str] = []
            for code in re.findall(r"串号 ([A-Z0-9]{8})", joined):
                if code not in codes:
                    codes.append(code)
            picked = codes[:2]
            body = "这一周岛上讨论了不少具体的问题：有人在琢磨创作里的卡点，也有人把日常的观察写成了记录。"
            for code in picked:
                body += f"\n\n可以回看的串：>>{code}"
            payload = {
                "schema": "island.content/v1",
                "kind": "weekly_report",
                "title": "测试周报 · 本周回声",
                "body": body,
                "thread_codes": picked,
            }
        elif thread_id:
            payload = replies_bundle(thread_id)
            pending = []
            for match in re.finditer(r'as=(\{[^\n]+?\})，reply_to="no:(\d+)"', joined):
                try:
                    speaker = json.loads(match.group(1))
                except ValueError:
                    continue
                if speaker not in [item[1] for item in pending]:
                    pending.append((speaker, int(match.group(2))))
            for index, (speaker, target_no) in enumerate(pending):
                ref = (
                    payload["items"][index]["ref"]
                    if index < len(payload["items"])
                    else f"p{index + 1}"
                )
                item = {
                    "ref": ref,
                    "as": speaker,
                    "reply_to": f"no:{target_no}",
                    "body": "我接着回你：刚才你回复我的那句，我想了想，还是想再说明白一点。",
                    "stance": "补充",
                    "reason": "被回复的岛民接回这个问题。",
                }
                if index < len(payload["items"]):
                    payload["items"][index] = item
                else:
                    payload["items"].append(item)
            if not pending and "「我」刚刚在最后发了一条回复" in joined:
                cast_match = re.search(r'as 用 \{"type":"cast","code":"([a-z0-9]{6})"\}', joined)
                if cast_match:
                    payload["items"][0]["as"] = {"type": "cast", "code": cast_match.group(1)}
            if self.resident_code:
                payload["items"].append(
                    {
                        "ref": "r3",
                        "as": {"type": "resident", "code": self.resident_code},
                        "reply_to": "op",
                        "body": "常驻岛民也来插一句。",
                        "stance": "补充",
                    }
                )
        else:
            raise AssertionError("SmartFakeLLM could not infer a bundle from the prompt")
        return ChatResult(content=json.dumps(payload, ensure_ascii=False), usage={"total_tokens": 30})
