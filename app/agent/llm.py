"""OpenAI-совместимый chat completions (+ tool calling, stream)."""

from __future__ import annotations

import json
from typing import Any, Iterator, Protocol

import httpx

from app.agent.textutil import ThinkStreamFilter, strip_thinking
from app.config import Settings, get_settings
from app.tools.schemas import TOOL_DEFINITIONS


class LLMClient(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        ...

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yields chunks: content_delta (str), then final message dict under key 'message'."""
        ...


def _prepare_messages(
    messages: list[dict[str, Any]], settings: Settings
) -> list[dict[str, Any]]:
    """Вставляет /no_think: CLI --think=false у Ollama не отключает reasoning в content-потоке."""
    prepared = [dict(m) for m in messages]
    if not settings.llm_disable_thinking:
        return prepared
    if prepared and prepared[0].get("role") == "system":
        content = prepared[0].get("content") or ""
        if "/no_think" not in content:
            prepared[0]["content"] = f"/no_think\n{content}"
    else:
        prepared.insert(0, {"role": "system", "content": "/no_think"})
    return prepared


def _clean_message(message: dict[str, Any]) -> dict[str, Any]:
    """Оставляем только содержательный content; reasoning не используем как ответ."""
    out = dict(message)
    out["content"] = strip_thinking(out.get("content"))
    out.pop("reasoning", None)
    return out


class OpenAICompatibleLLM:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.settings.llm_api_key.strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _body(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None,
        stream: bool,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": _prepare_messages(messages, self.settings),
            "temperature": 0.1,
            "stream": stream,
        }
        if self.settings.llm_disable_thinking:
            body["think"] = False
        if tools is not None:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        return body

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        timeout = self.settings.agent_dependency_timeout_sec
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                url,
                headers=self._headers(),
                json=self._body(messages, tools=tools, stream=False),
            )
            response.raise_for_status()
            payload = response.json()
        choice = payload["choices"][0]["message"]
        payload["choices"][0]["message"] = _clean_message(choice)
        return payload

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> Iterator[dict[str, Any]]:
        url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        timeout = self.settings.agent_dependency_timeout_sec
        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        role = "assistant"
        think_filter = ThinkStreamFilter()

        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "POST",
                url,
                headers=self._headers(),
                json=self._body(messages, tools=tools, stream=True),
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if not line:
                        continue
                    if line.startswith("data: "):
                        data = line[6:].strip()
                    else:
                        continue
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    delta = chunk["choices"][0].get("delta") or {}
                    if delta.get("role"):
                        role = delta["role"]
                    # reasoning / thinking игнорируем — не текст ответа
                    piece = delta.get("content") or ""
                    if piece:
                        content_parts.append(piece)
                        cleaned = think_filter.feed(piece)
                        if cleaned:
                            yield {"content_delta": cleaned}
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        slot = tool_calls.setdefault(
                            idx,
                            {
                                "id": tc.get("id") or f"call_{idx}",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
                tail = think_filter.flush()
                if tail:
                    yield {"content_delta": tail}

        message: dict[str, Any] = {
            "role": role,
            "content": strip_thinking("".join(content_parts)),
        }
        if tool_calls:
            message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
        yield {"message": message}


class ScriptedLLM:
    """Имитатор: очередь ответов; stream отдаёт content посимвольно."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls = 0

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        if self.calls >= len(self.responses):
            raise RuntimeError("ScriptedLLM: no more responses")
        item = self.responses[self.calls]
        self.calls += 1
        return {"choices": [{"message": _clean_message(dict(item))}]}

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict] | None = None,
    ) -> Iterator[dict[str, Any]]:
        raw = self.chat(messages, tools=tools)
        message = raw["choices"][0]["message"]
        if message.get("tool_calls"):
            yield {"message": message}
            return
        content = message.get("content") or ""
        # Реальный stream у ScriptedLLM — посимвольно (для тестов SSE/TTFT).
        for ch in content:
            yield {"content_delta": ch}
        yield {"message": message}


def default_tools() -> list[dict]:
    return TOOL_DEFINITIONS
