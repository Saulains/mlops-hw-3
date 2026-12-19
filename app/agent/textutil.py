"""Очистка thinking / reasoning из ответов модели."""

from __future__ import annotations

import re

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)
_OPEN = "<think>"
_CLOSE = "</think>"


def _without_thinking(text: str) -> str:
    cleaned = _THINK_BLOCK.sub("", text)
    return _THINK_OPEN.sub("", cleaned)


def strip_thinking(text: str | None) -> str:
    if not text:
        return ""
    return _without_thinking(text).strip()


def is_substantive_text(text: str | None) -> bool:
    """Непустой содержательный фрагмент (не пробелы / не thinking)."""
    if not text:
        return False
    return bool(_without_thinking(text).strip())


def _partial_suffix(text: str, tag: str) -> int:
    lower = text.lower()
    needle = tag.lower()
    max_n = min(len(lower), len(needle) - 1)
    for n in range(max_n, 0, -1):
        if needle.startswith(lower[-n:]):
            return n
    return 0


class ThinkStreamFilter:
    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        out: list[str] = []
        while True:
            if self._in_think:
                idx = self._buf.lower().find(_CLOSE)
                if idx < 0:
                    keep = len(_CLOSE) - 1
                    self._buf = self._buf[-keep:] if len(self._buf) > keep else self._buf
                    break
                self._buf = self._buf[idx + len(_CLOSE) :]
                self._in_think = False
                continue
            idx = self._buf.lower().find(_OPEN)
            if idx < 0:
                hold = _partial_suffix(self._buf, _OPEN)
                if hold:
                    out.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                else:
                    out.append(self._buf)
                    self._buf = ""
                break
            out.append(self._buf[:idx])
            self._buf = self._buf[idx + len(_OPEN) :]
            self._in_think = True
        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._buf = ""
            return ""
        leftover = self._buf
        self._buf = ""
        return leftover
