"""Валидация аргументов инструментов до исполнения."""

from __future__ import annotations

from typing import Any

from app.tools.schemas import TOOL_NAMES

_TRUSTED_ONLY = frozenset({"user_id", "tenant_id", "role", "token"})


class ToolValidationError(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


def validate_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in TOOL_NAMES:
        raise ToolValidationError(f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise ToolValidationError("arguments must be an object")

    # Аргументы модели с чужим user_id/tenant_id игнорируются.
    cleaned = {k: v for k, v in arguments.items() if k not in _TRUSTED_ONLY}

    if name == "search_knowledge":
        query = cleaned.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ToolValidationError("search_knowledge.query must be a non-empty string")
        return {"query": query.strip()}

    if name == "get_account":
        if cleaned:
            raise ToolValidationError("get_account accepts no arguments")
        return {}

    if name == "get_service_status":
        service_id = cleaned.get("service_id")
        if service_id not in {"upload", "auth", "search"}:
            raise ToolValidationError("invalid service_id")
        extra = set(cleaned) - {"service_id"}
        if extra:
            raise ToolValidationError(f"unexpected fields: {sorted(extra)}")
        return {"service_id": service_id}

    if name == "get_ticket":
        ticket_id = cleaned.get("ticket_id")
        if not isinstance(ticket_id, str) or not ticket_id.strip():
            raise ToolValidationError("ticket_id must be a non-empty string")
        extra = set(cleaned) - {"ticket_id"}
        if extra:
            raise ToolValidationError(f"unexpected fields: {sorted(extra)}")
        return {"ticket_id": ticket_id.strip()}

    if name == "create_ticket":
        required = ("service_id", "subject", "description", "priority")
        for key in required:
            if key not in cleaned:
                raise ToolValidationError(f"missing field: {key}")
        if cleaned["service_id"] not in {"upload", "auth", "search"}:
            raise ToolValidationError("invalid service_id")
        if cleaned["priority"] not in {"P1", "P2", "P3"}:
            raise ToolValidationError("invalid priority")
        for key in ("subject", "description"):
            if not isinstance(cleaned[key], str) or not cleaned[key].strip():
                raise ToolValidationError(f"{key} must be a non-empty string")
        extra = set(cleaned) - set(required)
        if extra:
            raise ToolValidationError(f"unexpected fields: {sorted(extra)}")
        return {
            "service_id": cleaned["service_id"],
            "subject": cleaned["subject"].strip(),
            "description": cleaned["description"].strip(),
            "priority": cleaned["priority"],
        }

    raise ToolValidationError(f"unknown tool: {name}")
