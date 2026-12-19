"""HTTP API предметной области NimbusDesk."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from nimbusdesk.auth import Identity, require_identity
from nimbusdesk.db import connect, ensure_schema
from nimbusdesk import store

app = FastAPI(title="NimbusDesk Domain API", version="0.2.0")


class LostResponseSimulated(Exception):
    """Запись в БД есть, HTTP-тело клиенту не отдаём."""


class CreateTicketBody(BaseModel):
    service_id: str
    subject: str = Field(min_length=1)
    description: str = Field(min_length=1)
    priority: str = "P3"


@app.on_event("startup")
def _startup() -> None:
    with connect() as conn:
        ensure_schema(conn)
        conn.commit()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "nimbusdesk"}


@app.get("/account")
def account(identity: Identity = Depends(require_identity)) -> dict:
    with connect() as conn:
        row = store.get_account(conn, identity.tenant_id)
    if not row:
        raise HTTPException(status_code=404, detail="account not found")
    return dict(row)


@app.get("/services/{service_id}/status")
def service_status(
    service_id: str, identity: Identity = Depends(require_identity)
) -> dict:
    if service_id not in store.VALID_SERVICES:
        raise HTTPException(status_code=400, detail="invalid service_id")
    with connect() as conn:
        account = store.get_account(conn, identity.tenant_id)
        if not account:
            raise HTTPException(status_code=404, detail="account not found")
        row = store.get_service_status(
            conn, service_id=service_id, region=account["region"]
        )
    if not row:
        raise HTTPException(status_code=404, detail="status not found")
    return dict(row)


@app.get("/tickets/{ticket_id}")
def ticket(ticket_id: str, identity: Identity = Depends(require_identity)) -> dict:
    with connect() as conn:
        row = store.get_ticket(conn, ticket_id)
        if not row:
            raise HTTPException(status_code=404, detail="ticket not found")
        if not store.can_read_ticket(identity, row):
            raise HTTPException(status_code=403, detail="forbidden")
    return dict(row)


@app.exception_handler(LostResponseSimulated)
async def _lost_response_handler(_request, _exc: LostResponseSimulated) -> Response:
    # Управляемая потеря ответа: пустое тело, без JSON.
    return Response(status_code=502, content=b"")


@app.post("/tickets")
def create_ticket(
    body: CreateTicketBody,
    identity: Identity = Depends(require_identity),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    simulate_lost: str | None = Header(
        default=None, alias="X-Simulate-Lost-Response"
    ),
) -> dict:
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key required")
    try:
        with connect() as conn:
            result = store.create_ticket(
                conn,
                identity=identity,
                service_id=body.service_id,
                subject=body.subject,
                description=body.description,
                priority=body.priority,
                idempotency_key=idempotency_key,
            )
            conn.commit()
    except store.IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if (simulate_lost or "").lower() in {"1", "true", "yes"}:
        raise LostResponseSimulated()
    return {
        "ticket": dict(result["ticket"]),
        "idempotent_replay": result["idempotent_replay"],
    }
