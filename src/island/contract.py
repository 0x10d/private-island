"""The structured content contract island.content/v1.

AI never writes to the database directly. It fills one of these bundles, which
is parsed and validated before the program assigns ids, post numbers and codes.
"""
from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator


SCHEMA_ID = "island.content/v1"
Stance = Literal["附和", "追问", "挑刺", "补充", "歪楼", "玩梗"]
STANCES: tuple[str, ...] = ("附和", "追问", "挑刺", "补充", "歪楼", "玩梗")


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)


class NewSpeaker(ContractModel):
    type: Literal["new"]


class ResidentSpeaker(ContractModel):
    type: Literal["resident"]
    code: str = Field(min_length=1, max_length=32)


class CastSpeaker(ContractModel):
    """An ephemeral islander already remembered in this particular thread."""

    type: Literal["cast"]
    code: str = Field(min_length=1, max_length=32)


Speaker = Annotated[NewSpeaker | ResidentSpeaker | CastSpeaker, Field(discriminator="type")]
MAX_REPLY_ITEMS = 30


class ReplyItem(ContractModel):
    ref: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,15}$")
    speaker: Speaker = Field(alias="as")
    reply_to: str | None = None
    quotes: list[str] = Field(default_factory=list, max_length=4)
    body: str = Field(min_length=1, max_length=4000)
    stance: Stance | None = None
    reason: str | None = Field(default=None, max_length=500)
    # Optional short in-thread memory update for a remembered islander.
    memory: str = Field(default="", max_length=400)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body 不能为空")
        return value

    @field_validator("ref")
    @classmethod
    def _ref_not_op(cls, value: str) -> str:
        if value.lower() == "op":
            raise ValueError('ref 不能叫 "op"（这是保留的一楼引用）')
        return value

    @field_validator("reply_to")
    @classmethod
    def _reply_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value

    @field_validator("quotes")
    @classmethod
    def _quotes_not_blank(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()]


def _unique_refs(items: list[ReplyItem]) -> None:
    refs = [item.ref for item in items]
    if len(refs) != len(set(refs)):
        raise ValueError("同一批回复的 ref 不能重复")


class RepliesBundle(ContractModel):
    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["replies"]
    thread: str = Field(min_length=1, max_length=64)
    items: list[ReplyItem] = Field(min_length=1, max_length=MAX_REPLY_ITEMS)

    @model_validator(mode="after")
    def _check_refs(self) -> "RepliesBundle":
        _unique_refs(self.items)
        return self


class ThreadOpenBundle(ContractModel):
    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["thread_open"]
    thread: str = Field(min_length=1, max_length=64)
    speaker: Speaker = Field(alias="as")
    body: str = Field(min_length=1, max_length=8000)
    replies: list[ReplyItem] = Field(default_factory=list, max_length=8)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body 不能为空")
        return value

    @model_validator(mode="after")
    def _check_refs(self) -> "ThreadOpenBundle":
        _unique_refs(self.replies)
        return self


class ThreadStubItem(ContractModel):
    title: str = Field(min_length=2, max_length=80)
    hook: str = Field(min_length=2, max_length=200)


class ThreadStubBundle(ContractModel):
    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["thread_stub"]
    board: str = Field(min_length=1, max_length=80)
    items: list[ThreadStubItem] = Field(min_length=1, max_length=3)


class BoardPromptBundle(ContractModel):
    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["board_prompt"]
    board: str = Field(min_length=1, max_length=80)
    system_prompt: str = Field(min_length=20, max_length=4000)

    @field_validator("system_prompt")
    @classmethod
    def _prompt_not_blank(cls, value: str) -> str:
        if len(value.strip()) < 20:
            raise ValueError("system_prompt 需要是一段完整的版块氛围说明，至少 20 个字符")
        return value


class OpContinueBundle(ContractModel):
    """The thread starter writes another installment under the same identity."""

    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["op_continue"]
    thread: str = Field(min_length=1, max_length=64)
    body: str = Field(min_length=1, max_length=8000)
    persona: str = Field(default="", max_length=400)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body 不能为空")
        return value


class WeeklyReportBundle(ContractModel):
    schema_version: Literal["island.content/v1"] = Field(alias="schema")
    kind: Literal["weekly_report"]
    title: str = Field(min_length=2, max_length=80)
    body: str = Field(min_length=20, max_length=8000)
    thread_codes: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body 不能为空")
        return value

    @field_validator("thread_codes")
    @classmethod
    def _codes(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for code in value:
            code = code.strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{8}", code):
                raise ValueError(f"thread_codes 里的串号格式不对：{code}")
            if code not in out:
                out.append(code)
        return out


Bundle = Annotated[
    RepliesBundle
    | ThreadOpenBundle
    | ThreadStubBundle
    | BoardPromptBundle
    | OpContinueBundle
    | WeeklyReportBundle,
    Field(discriminator="kind"),
]
BUNDLE_ADAPTER: TypeAdapter[Any] = TypeAdapter(Bundle)


def strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def loads_json_object(text: str) -> Any:
    """Parse JSON, tolerating code fences and chatter around one object."""
    candidate = strip_code_fence(text)
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start >= 0 and end > start:
            return json.loads(candidate[start : end + 1])
        raise


def parse_bundle(raw: str | dict[str, Any]) -> Any:
    data = loads_json_object(raw) if isinstance(raw, str) else raw
    return BUNDLE_ADAPTER.validate_python(data)


def bundle_to_dict(bundle: Any) -> dict[str, Any]:
    return bundle.model_dump(by_alias=True)
