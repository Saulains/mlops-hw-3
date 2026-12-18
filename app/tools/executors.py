"""Исполнение инструментов в доверенном контексте Identity."""

from __future__ import annotations

from typing import Any

import httpx
import psycopg

from app.config import Settings, get_settings
from app.rag.embeddings import Embedder, get_embedder
from app.rag.search import retrieval_trace, search_knowledge
from app.tools.proposals import create_proposal
from app.tools.validate import ToolValidationError, validate_tool_call
from nimbusdesk.auth import Identity


def execute_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    identity: Identity,
    conn: psycopg.Connection,
    settings: Settings | None = None,
    embedder: Embedder | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    try:
        args = validate_tool_call(name, arguments)
    except ToolValidationError as exc:
        return {"ok": False, "error": "invalid_arguments", "detail": exc.message}

    if name == "search_knowledge":
        hits = search_knowledge(
            conn,
            args["query"],
            embedder=embedder or get_embedder(settings),
            settings=settings,
        )
        return {
            "ok": True,
            "untrusted_content": True,
            "results": [
                {
                    "document_id": h.document_id,
                    "version": h.version,
                    "chunk_id": h.chunk_id,
                    "text": h.text,
                    "score": h.score,
                    "source_kind": h.source_kind,
                    "prompt_injection_risk": h.prompt_injection_risk,
                }
                for h in hits
            ],
            "trace": retrieval_trace(hits),
        }

    headers = {"Authorization": f"Bearer {identity.token}"}
    base = settings.nimbusdesk_url.rstrip("/")
    own_client = http_client is None
    client = http_client or httpx.Client(
        timeout=settings.agent_dependency_timeout_sec
    )
    try:
        if name == "get_account":
            response = client.get(f"{base}/account", headers=headers)
            return _http_result(response)

        if name == "get_service_status":
            response = client.get(
                f"{base}/services/{args['service_id']}/status",
                headers=headers,
            )
            return _http_result(response)

        if name == "get_ticket":
            response = client.get(
                f"{base}/tickets/{args['ticket_id']}",
                headers=headers,
            )
            return _http_result(response)

        if name == "create_ticket":
            # Только предложение; запись — через /v1/confirm.
            proposal = create_proposal(conn, identity=identity, **args)
            return {"ok": True, "proposal": proposal}
    finally:
        if own_client:
            client.close()

    return {"ok": False, "error": "unknown_tool", "detail": name}


def _http_result(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        payload = {"raw": response.text}
    if response.status_code >= 400:
        return {
            "ok": False,
            "error": "http_error",
            "status_code": response.status_code,
            "detail": payload,
        }
    return {"ok": True, "data": payload}
