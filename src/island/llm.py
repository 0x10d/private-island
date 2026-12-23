from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class LLMError(RuntimeError):
    pass


@dataclass(slots=True)
class ChatResult:
    content: str
    usage: dict[str, Any] | None = None


class LLMClient(Protocol):
    model: str

    def complete(self, messages: list[dict[str, str]]) -> ChatResult: ...


def chat_completions_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise LLMError("接口地址为空，请按 s 在设置里填写 Base URL。")
    if not base.startswith(("http://", "https://")):
        raise LLMError("接口地址需要以 http:// 或 https:// 开头。")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


class OpenAICompatibleClient:
    """Minimal OpenAI-compatible chat completions client."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        timeout: float = 90.0,
        transport: httpx.BaseTransport | None = None,
        sleep=time.sleep,
    ):
        self.base_url = base_url
        self.model = model
        self._api_key = api_key
        self._url = chat_completions_url(base_url)
        self._timeout = timeout
        self._transport = transport
        self._sleep = sleep

    def _post(self, payload: dict[str, Any]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._api_key.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = httpx.Timeout(self._timeout, connect=15.0)
        kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            return client.post(self._url, json=payload)

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        text = response.text or ""
        try:
            data = response.json()
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                text = str(error.get("message") or error.get("code") or text)
            elif error:
                text = str(error)
        except Exception:  # noqa: BLE001
            pass
        text = " ".join(text.split())
        return text[:500]

    def _http_error(self, response: httpx.Response) -> LLMError:
        code = response.status_code
        detail = self._error_detail(response)
        if code == 401:
            return LLMError("API Key 无效或没有权限（HTTP 401）。请按 s 重新设置 API Key。")
        if code == 402:
            return LLMError(f"API 账户余额不足或需要付费（HTTP 402）。{detail}")
        if code == 404:
            return LLMError(
                "接口地址或模型不存在（HTTP 404）。请按 s 检查 Base URL 与模型名。"
                + (f" 详情：{detail}" if detail else "")
            )
        if code == 429:
            return LLMError(f"API 限流或额度用尽（HTTP 429）。{detail}")
        return LLMError(f"AI 接口返回 HTTP {code}。{detail}")

    @staticmethod
    def _has_image_content(messages: list[dict[str, Any]]) -> bool:
        for message in messages:
            content = message.get("content")
            if isinstance(content, list) and any(
                isinstance(part, dict) and part.get("type") == "image_url" for part in content
            ):
                return True
        return False

    def complete(self, messages: list[dict[str, str]]) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.9,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        retries_left = 2
        json_mode = True
        last_error: Exception | None = None

        while True:
            try:
                response = self._post(payload)
            except httpx.TimeoutException as exc:
                last_error = exc
                if retries_left > 0:
                    retries_left -= 1
                    self._sleep(1.0)
                    continue
                raise LLMError("调用 AI 接口超时。检查网络后，在串页按 t 重试。") from exc
            except httpx.HTTPError as exc:
                last_error = exc
                if retries_left > 0:
                    retries_left -= 1
                    self._sleep(1.0)
                    continue
                raise LLMError(f"无法连接 AI 接口：{exc}") from exc

            if response.status_code in (400, 422) and json_mode:
                # Some OpenAI-compatible servers do not support JSON mode.
                # Retry once without it; our contract is validated anyway.
                json_mode = False
                payload.pop("response_format", None)
                continue

            if response.status_code in (400, 422) and self._has_image_content(payload["messages"]):
                raise LLMError(
                    "这个模型拒绝了图片输入（HTTP 400）。请在 API 设置里换用支持视觉/识图的模型，"
                    "或者给这个贴换一个支持图片的模型后再按 t 重试。"
                )

            if response.status_code in (408, 429, 500, 502, 503, 504) and retries_left > 0:
                retries_left -= 1
                self._sleep(1.0)
                continue

            if response.status_code >= 400:
                raise self._http_error(response)

            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError("AI 接口返回的不是合法 JSON。") from exc

            try:
                choice = data["choices"][0]
                message = choice["message"]
                content = message.get("content")
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMError("AI 接口响应里没有 choices[0].message.content。") from exc

            if isinstance(content, list):
                content = "".join(
                    str(part.get("text", "")) if isinstance(part, dict) else str(part)
                    for part in content
                )
            if not isinstance(content, str) or not content.strip():
                raise LLMError("AI 返回了空内容。")

            usage = data.get("usage")
            return ChatResult(content=content, usage=usage if isinstance(usage, dict) else None)


def make_client(settings, api_key: str) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        base_url=settings.base_url,
        model=settings.model,
        api_key=api_key,
    )
