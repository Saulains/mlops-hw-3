"""Диалоги, сообщения и состояния запросов."""

from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg

from nimbusdesk.auth import Identity


class DialogConflict(Exception):
    """Второй одновременный запрос к тому же диалогу."""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_or_create_dialog(
    conn: psycopg.Connection,
    identity: Identity,
    dialog_id: str | None,
) -> dict:
    if dialog_id:
        row = conn.execute(
            "SELECT * FROM dialogs WHERE dialog_id = %s",
            (dialog_id,),
        ).fetchone()
        if not row:
            raise ValueError("dialog not found")
        if row["user_id"] != identity.user_id:
            raise PermissionError("dialog belongs to another user")
        return dict(row)

    dialog_id = new_id("dlg")
    conn.execute(
        """
        INSERT INTO dialogs (dialog_id, user_id)
        VALUES (%s, %s)
        """,
        (dialog_id, identity.user_id),
    )
    row = conn.execute(
        "SELECT * FROM dialogs WHERE dialog_id = %s",
        (dialog_id,),
    ).fetchone()
    assert row is not None
    return dict(row)


def list_dialogs(conn: psycopg.Connection, user_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT dialog_id, user_id, title, created_at, updated_at
        FROM dialogs
        WHERE user_id = %s
        ORDER BY updated_at DESC
        """,
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def try_lock_dialog(
    conn: psycopg.Connection, dialog_id: str, request_id: str
) -> None:
    row = conn.execute(
        """
        UPDATE dialogs
        SET locked_by_request_id = %s, updated_at = NOW()
        WHERE dialog_id = %s AND locked_by_request_id IS NULL
        RETURNING dialog_id
        """,
        (request_id, dialog_id),
    ).fetchone()
    if not row:
        raise DialogConflict(f"dialog {dialog_id} is busy")


def unlock_dialog(conn: psycopg.Connection, dialog_id: str, request_id: str) -> None:
    conn.execute(
        """
        UPDATE dialogs
        SET locked_by_request_id = NULL, updated_at = NOW()
        WHERE dialog_id = %s AND locked_by_request_id = %s
        """,
        (dialog_id, request_id),
    )


def create_request(
    conn: psycopg.Connection,
    *,
    dialog_id: str,
    user_id: str,
    user_message: str,
) -> str:
    request_id = new_id("req")
    conn.execute(
        """
        INSERT INTO agent_requests (
            request_id, dialog_id, user_id, status, user_message
        ) VALUES (%s, %s, %s, 'running', %s)
        """,
        (request_id, dialog_id, user_id, user_message),
    )
    return request_id


def finish_request(
    conn: psycopg.Connection,
    *,
    request_id: str,
    status: str,
    answer: str | None,
    tool_trace: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    proposals: list[dict[str, Any]],
) -> None:
    conn.execute(
        """
        UPDATE agent_requests
        SET status = %s,
            answer = %s,
            tool_trace = %s::jsonb,
            sources = %s::jsonb,
            proposals = %s::jsonb,
            finished_at = NOW()
        WHERE request_id = %s
        """,
        (
            status,
            answer,
            json.dumps(tool_trace, ensure_ascii=False),
            json.dumps(sources, ensure_ascii=False),
            json.dumps(proposals, ensure_ascii=False),
            request_id,
        ),
    )


def append_completed_turn(
    conn: psycopg.Connection,
    *,
    dialog_id: str,
    user_id: str,
    request_id: str,
    user_message: str,
    assistant_message: str,
) -> None:
    """Только завершённые реплики попадают в историю."""
    conn.execute(
        """
        INSERT INTO messages (dialog_id, user_id, role, content, status, request_id)
        VALUES (%s, %s, 'user', %s, 'completed', %s)
        """,
        (dialog_id, user_id, user_message, request_id),
    )
    conn.execute(
        """
        INSERT INTO messages (dialog_id, user_id, role, content, status, request_id)
        VALUES (%s, %s, 'assistant', %s, 'completed', %s)
        """,
        (dialog_id, user_id, assistant_message, request_id),
    )
    conn.execute(
        "UPDATE dialogs SET updated_at = NOW() WHERE dialog_id = %s",
        (dialog_id,),
    )


def list_messages(
    conn: psycopg.Connection, dialog_id: str, *, user_id: str
) -> list[dict]:
    owner = conn.execute(
        "SELECT user_id FROM dialogs WHERE dialog_id = %s",
        (dialog_id,),
    ).fetchone()
    if not owner:
        raise ValueError("dialog not found")
    if owner["user_id"] != user_id:
        raise PermissionError("dialog belongs to another user")
    rows = conn.execute(
        """
        SELECT message_id, role, content, status, request_id, created_at
        FROM messages
        WHERE dialog_id = %s AND status = 'completed'
        ORDER BY message_id
        """,
        (dialog_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def history_for_llm(conn: psycopg.Connection, dialog_id: str, *, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        """
        SELECT role, content
        FROM messages
        WHERE dialog_id = %s AND status = 'completed' AND role IN ('user', 'assistant')
        ORDER BY message_id DESC
        LIMIT %s
        """,
        (dialog_id, limit),
    ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
