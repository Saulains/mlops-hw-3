"""Очистка thinking / reasoning из ответов модели."""

from __future__ import annotations

import re

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _THINK_BLOCK.sub("", text)
    cleaned = _THINK_OPEN.sub("", cleaned)
    return cleaned.strip()


def is_substantive_text(text: str | None) -> bool:
    """Непустой содержательный фрагмент (не пробелы / не thinking)."""
    return bool(strip_thinking(text or "").strip())
