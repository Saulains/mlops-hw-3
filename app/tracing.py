"""Компактные JSONL-трассы без внешних сервисов мониторинга."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings

_SECRET_KEYS = frozenset(
    {
        "authorization",
        "token",
        "api_key",
        "llm_api_key",
        "password",
        "secret",
        "idempotency_key",
    }
)


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if str(key).lower() in _SECRET_KEYS:
                out[key] = "[redacted]"
            else:
                out[key] = _sanitize(item)
        return out
    if isinstance(value, list):
        return [_sanitize(v) for v in value]
    return value


class RequestTrace:
    def __init__(
        self,
        request_id: str,
        *,
        settings: Settings | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.request_id = request_id
        self.enabled = (
            self.settings.tracing_enabled if enabled is None else enabled
        )
        self.started = time.perf_counter()
        self.ttft_ms: float | None = None
        self._first_text = False
        self.path: Path | None = None
        if self.enabled:
            directory = self.settings.resolve_path(self.settings.tracing_dir)
            directory.mkdir(parents=True, exist_ok=True)
            self.path = directory / f"{request_id}.jsonl"
            self.emit(
                "request_start",
                config_version=self.settings.config_version,
                llm_model=self.settings.llm_model,
                embedding_model=self.settings.embedding_model,
            )

    def emit(self, event: str, **payload: Any) -> None:
        if not self.enabled or self.path is None:
            return
        row = {
            "ts": time.time(),
            "request_id": self.request_id,
            "event": event,
            **_sanitize(payload),
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def note_text(self, fragment: str) -> None:
        if self._first_text or not fragment or not fragment.strip():
            return
        self._first_text = True
        self.ttft_ms = (time.perf_counter() - self.started) * 1000.0
        self.emit("first_text", ttft_ms=round(self.ttft_ms, 2))

    def finish(
        self,
        *,
        status: str,
        sources: list[dict] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        duration_ms = (time.perf_counter() - self.started) * 1000.0
        summary = {
            "status": status,
            "duration_ms": round(duration_ms, 2),
            "ttft_ms": round(self.ttft_ms, 2) if self.ttft_ms is not None else None,
            "sources": sources or [],
            "error": error,
            "config_version": self.settings.config_version,
            "llm_model": self.settings.llm_model,
        }
        self.emit("request_end", **summary)
        return summary
