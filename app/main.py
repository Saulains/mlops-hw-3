"""FastAPI агента: chat, SSE, память, диалоги, подтверждение."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Iterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth import require_identity
from app.chat_service import handle_chat, handle_chat_stream
from app.config import get_settings
from app.confirm import ConfirmError, confirm_proposal
from app.db import connect, ensure_schema
from app.storage import dialogs as dialog_store
from app.storage import memory as memory_store
from nimbusdesk.auth import Identity
from nimbusdesk.db import ensure_schema as ensure_domain_schema

app = FastAPI(title="NimbusDesk Agent", version="0.5.0")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    dialog_id: str | None = None


class ConfirmRequest(BaseModel):
    idempotency_key: str = Field(min_length=1)
    simulate_lost_response: bool = False


class MemoryWrite(BaseModel):
    memory_key: str = Field(min_length=1)
    value: str = Field(min_length=1)


def _sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


@app.on_event("startup")
def _startup() -> None:
    with connect() as conn:
        ensure_schema(conn)
        ensure_domain_schema(conn)
        conn.commit()


@app.get("/health")
def health() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.app_name,
        "llm_configured": settings.llm_configured,
        "llm_model": settings.llm_model,
        "llm_base_url": settings.llm_base_url,
        "embedding_model": settings.embedding_model,
        "config_version": settings.config_version,
        "prompt_version": settings.agent_prompt_version,
    }


@app.post("/v1/chat")
def chat(body: ChatRequest, identity: Identity = Depends(require_identity)) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        ensure_domain_schema(conn)
        try:
            result = handle_chat(
                conn,
                identity=identity,
                message=body.message,
                dialog_id=body.dialog_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    if result.get("status") == "conflict":
        raise HTTPException(status_code=409, detail=result)
    return result


@app.post("/v1/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    identity: Identity = Depends(require_identity),
) -> StreamingResponse:
    async def event_gen():
        disconnected = {"value": False}

        def cancel_check() -> bool:
            return disconnected["value"]

        def next_event(iterator: Iterator[dict[str, Any]]):
            try:
                return next(iterator), False
            except StopIteration:
                return None, True

        conn = connect()
        try:
            ensure_schema(conn)
            ensure_domain_schema(conn)
            stream = handle_chat_stream(
                conn,
                identity=identity,
                message=body.message,
                dialog_id=body.dialog_id,
                cancel_check=cancel_check,
            )
            while True:
                if await request.is_disconnected():
                    disconnected["value"] = True
                event, done = await asyncio.to_thread(next_event, stream)
                if done:
                    break
                assert event is not None
                yield _sse(event.get("type") or "message", event)
        except ValueError as exc:
            yield _sse("done", {"status": "failed", "answer": str(exc)})
        except PermissionError as exc:
            yield _sse("done", {"status": "failed", "answer": str(exc)})
        finally:
            conn.close()

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.get("/v1/dialogs")
def dialogs(identity: Identity = Depends(require_identity)) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        items = dialog_store.list_dialogs(conn, identity.user_id)
    return {"dialogs": items}


@app.get("/v1/dialogs/{dialog_id}/messages")
def dialog_messages(
    dialog_id: str, identity: Identity = Depends(require_identity)
) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        try:
            items = dialog_store.list_messages(
                conn, dialog_id, user_id=identity.user_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"dialog_id": dialog_id, "messages": items}


@app.post("/v1/memory")
def memory_remember(
    body: MemoryWrite, identity: Identity = Depends(require_identity)
) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        fact = memory_store.upsert_fact(
            conn,
            user_id=identity.user_id,
            memory_key=body.memory_key,
            text=body.value,
        )
        conn.commit()
    return {"fact": fact}


@app.put("/v1/memory/{memory_key}")
def memory_update(
    memory_key: str,
    body: MemoryWrite,
    identity: Identity = Depends(require_identity),
) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        fact = memory_store.upsert_fact(
            conn,
            user_id=identity.user_id,
            memory_key=memory_key,
            text=body.value,
        )
        conn.commit()
    return {"fact": fact}


@app.delete("/v1/memory/{memory_key}")
def memory_delete(
    memory_key: str, identity: Identity = Depends(require_identity)
) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        deleted = memory_store.delete_fact(
            conn, user_id=identity.user_id, memory_key=memory_key
        )
        conn.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="fact not found")
    return {"deleted": True, "memory_key": memory_key}


@app.get("/v1/memory/search")
def memory_search(
    q: str, identity: Identity = Depends(require_identity)
) -> dict:
    with connect() as conn:
        ensure_schema(conn)
        facts = memory_store.search_facts(
            conn, user_id=identity.user_id, query=q
        )
    return {"facts": facts}


@app.post("/v1/proposals/{proposal_id}/confirm")
def confirm_endpoint(
    proposal_id: str,
    body: ConfirmRequest,
    identity: Identity = Depends(require_identity),
    simulate_lost: bool = Query(False),
) -> dict:
    """Техническое подтверждение. simulate_lost — управляемая потеря HTTP-ответа."""
    with connect() as conn:
        ensure_domain_schema(conn)
        try:
            result = confirm_proposal(
                conn,
                proposal_id=proposal_id,
                identity=identity,
                idempotency_key=body.idempotency_key,
                simulate_lost_response=body.simulate_lost_response or simulate_lost,
            )
            conn.commit()
        except ConfirmError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return result
