"""Оркестрация chat: диалог, блокировка, память, stream, только completed в историю."""

from __future__ import annotations

from typing import Any, Callable, Iterator

import httpx
import psycopg

from app.agent.engine import run_agent, run_agent_events
from app.agent.llm import LLMClient, OpenAICompatibleLLM
from app.config import Settings, get_settings
from app.rag.embeddings import Embedder
from app.storage import dialogs as dialog_store
from app.storage import memory as memory_store
from app.storage.dialogs import DialogConflict
from app.tracing import RequestTrace
from nimbusdesk.auth import Identity

CancelCheck = Callable[[], bool]


def _memory_payload(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"memory_key": f["memory_key"], "text": f["text"], "score": f["score"]}
        for f in facts
    ]


def handle_chat(
    conn: psycopg.Connection,
    *,
    identity: Identity,
    message: str,
    dialog_id: str | None = None,
    llm: LLMClient | None = None,
    settings: Settings | None = None,
    embedder: Embedder | None = None,
    http_client: httpx.Client | None = None,
    cancel_check: CancelCheck | None = None,
    enable_trace: bool | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    llm = llm or OpenAICompatibleLLM(settings)

    dialog = dialog_store.get_or_create_dialog(conn, identity, dialog_id)
    request_id = dialog_store.create_request(
        conn,
        dialog_id=dialog["dialog_id"],
        user_id=identity.user_id,
        user_message=message,
    )
    conn.commit()

    try:
        dialog_store.try_lock_dialog(conn, dialog["dialog_id"], request_id)
        conn.commit()
    except DialogConflict:
        dialog_store.finish_request(
            conn,
            request_id=request_id,
            status="conflict",
            answer="Диалог уже обрабатывает другой запрос.",
            tool_trace=[],
            sources=[],
            proposals=[],
        )
        conn.commit()
        return {
            "status": "conflict",
            "dialog_id": dialog["dialog_id"],
            "request_id": request_id,
            "answer": "Диалог уже обрабатывает другой запрос.",
            "steps": 0,
            "tool_trace": [],
            "sources": [],
            "proposals": [],
            "memory_used": [],
        }

    trace = RequestTrace(request_id, settings=settings, enabled=enable_trace)
    try:
        history = dialog_store.history_for_llm(conn, dialog["dialog_id"])
        facts = memory_store.search_facts(
            conn,
            user_id=identity.user_id,
            query=message,
            embedder=embedder,
            settings=settings,
        )
        result = run_agent(
            message=message,
            identity=identity,
            conn=conn,
            llm=llm,
            settings=settings,
            embedder=embedder,
            http_client=http_client,
            history=history,
            memory_facts=facts,
            cancel_check=cancel_check,
            trace=trace,
        )
        status = result["status"]
        dialog_store.finish_request(
            conn,
            request_id=request_id,
            status=status,
            answer=result.get("answer"),
            tool_trace=result.get("tool_trace") or [],
            sources=result.get("sources") or [],
            proposals=result.get("proposals") or [],
        )
        if status == "completed" and result.get("answer"):
            dialog_store.append_completed_turn(
                conn,
                dialog_id=dialog["dialog_id"],
                user_id=identity.user_id,
                request_id=request_id,
                user_message=message,
                assistant_message=result["answer"],
            )
        conn.commit()
        return {
            **result,
            "dialog_id": dialog["dialog_id"],
            "request_id": request_id,
            "memory_used": _memory_payload(facts),
        }
    except Exception:
        conn.rollback()
        dialog_store.finish_request(
            conn,
            request_id=request_id,
            status="failed",
            answer=None,
            tool_trace=[],
            sources=[],
            proposals=[],
        )
        conn.commit()
        raise
    finally:
        dialog_store.unlock_dialog(conn, dialog["dialog_id"], request_id)
        conn.commit()


def handle_chat_stream(
    conn: psycopg.Connection,
    *,
    identity: Identity,
    message: str,
    dialog_id: str | None = None,
    llm: LLMClient | None = None,
    settings: Settings | None = None,
    embedder: Embedder | None = None,
    http_client: httpx.Client | None = None,
    cancel_check: CancelCheck | None = None,
    enable_trace: bool | None = None,
) -> Iterator[dict[str, Any]]:
    settings = settings or get_settings()
    llm = llm or OpenAICompatibleLLM(settings)

    dialog = dialog_store.get_or_create_dialog(conn, identity, dialog_id)
    request_id = dialog_store.create_request(
        conn,
        dialog_id=dialog["dialog_id"],
        user_id=identity.user_id,
        user_message=message,
    )
    conn.commit()

    base_meta = {
        "dialog_id": dialog["dialog_id"],
        "request_id": request_id,
    }

    try:
        dialog_store.try_lock_dialog(conn, dialog["dialog_id"], request_id)
        conn.commit()
    except DialogConflict:
        dialog_store.finish_request(
            conn,
            request_id=request_id,
            status="conflict",
            answer="Диалог уже обрабатывает другой запрос.",
            tool_trace=[],
            sources=[],
            proposals=[],
        )
        conn.commit()
        yield {
            "type": "done",
            "status": "conflict",
            "answer": "Диалог уже обрабатывает другой запрос.",
            "steps": 0,
            "tool_trace": [],
            "sources": [],
            "proposals": [],
            "memory_used": [],
            **base_meta,
        }
        return

    trace = RequestTrace(request_id, settings=settings, enabled=enable_trace)
    facts: list[dict[str, Any]] = []
    final: dict[str, Any] | None = None
    try:
        yield {"type": "status", "status": "running", **base_meta}
        history = dialog_store.history_for_llm(conn, dialog["dialog_id"])
        facts = memory_store.search_facts(
            conn,
            user_id=identity.user_id,
            query=message,
            embedder=embedder,
            settings=settings,
        )
        for event in run_agent_events(
            message=message,
            identity=identity,
            conn=conn,
            llm=llm,
            settings=settings,
            embedder=embedder,
            http_client=http_client,
            history=history,
            memory_facts=facts,
            cancel_check=cancel_check,
            trace=trace,
        ):
            if event.get("type") == "done":
                final = {k: v for k, v in event.items() if k != "type"}
                final.update(base_meta)
                final["memory_used"] = _memory_payload(facts)
                status = final["status"]
                dialog_store.finish_request(
                    conn,
                    request_id=request_id,
                    status=status,
                    answer=final.get("answer"),
                    tool_trace=final.get("tool_trace") or [],
                    sources=final.get("sources") or [],
                    proposals=final.get("proposals") or [],
                )
                if status == "completed" and final.get("answer"):
                    dialog_store.append_completed_turn(
                        conn,
                        dialog_id=dialog["dialog_id"],
                        user_id=identity.user_id,
                        request_id=request_id,
                        user_message=message,
                        assistant_message=final["answer"],
                    )
                conn.commit()
                yield {"type": "done", **final}
            else:
                yield {**event, **base_meta}

        assert final is not None
    except Exception as exc:
        conn.rollback()
        dialog_store.finish_request(
            conn,
            request_id=request_id,
            status="failed",
            answer=None,
            tool_trace=[],
            sources=[],
            proposals=[],
        )
        conn.commit()
        yield {
            "type": "done",
            "status": "failed",
            "answer": str(exc),
            "steps": 0,
            "tool_trace": [],
            "sources": [],
            "proposals": [],
            "memory_used": _memory_payload(facts),
            **base_meta,
        }
    finally:
        dialog_store.unlock_dialog(conn, dialog["dialog_id"], request_id)
        conn.commit()
