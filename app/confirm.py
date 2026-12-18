"""Техническое подтверждение предложения обращения."""

from __future__ import annotations

from typing import Any

import httpx
import psycopg

from app.config import Settings, get_settings
from app.tools.proposals import get_proposal
from nimbusdesk.auth import Identity
from nimbusdesk import store


class ConfirmError(Exception):
    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(detail))


def confirm_proposal(
    conn: psycopg.Connection,
    *,
    proposal_id: str,
    identity: Identity,
    idempotency_key: str,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    simulate_lost_response: bool = False,
) -> dict[str, Any]:
    settings = settings or get_settings()
    proposal = get_proposal(conn, proposal_id)
    if not proposal:
        raise ConfirmError(404, "proposal not found")
    if proposal["user_id"] != identity.user_id:
        raise ConfirmError(403, "forbidden")
    if proposal["status"] == "confirmed" and proposal.get("ticket_id"):
        ticket = store.get_ticket(conn, proposal["ticket_id"])
        return {
            "status": "already_confirmed",
            "ticket": dict(ticket) if ticket else None,
            "proposal_id": proposal_id,
            "idempotent_replay": True,
        }
    if proposal["status"] != "pending":
        raise ConfirmError(409, f"proposal status={proposal['status']}")

    headers = {
        "Authorization": f"Bearer {identity.token}",
        "Idempotency-Key": idempotency_key,
    }
    if simulate_lost_response:
        headers["X-Simulate-Lost-Response"] = "1"
    payload = {
        "service_id": proposal["service_id"],
        "subject": proposal["subject"],
        "description": proposal["description"],
        "priority": proposal["priority"],
    }
    own = http_client is None
    timeout = settings.agent_dependency_timeout_sec
    client = http_client or httpx.Client(timeout=timeout)
    try:
        response = client.post(
            f"{settings.nimbusdesk_url.rstrip('/')}/tickets",
            headers=headers,
            json=payload,
        )
    finally:
        if own:
            client.close()

    # Потеря ответа после записи: не-JSON / 502, но ticket уже в БД.
    if simulate_lost_response or response.status_code == 502:
        raise ConfirmError(
            502,
            {
                "error": "lost_response",
                "detail": "HTTP-ответ потерян после записи обращения",
                "idempotency_key": idempotency_key,
            },
        )

    if response.status_code >= 400:
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise ConfirmError(response.status_code, detail)

    data = response.json()
    ticket = data["ticket"]
    conn.execute(
        """
        UPDATE domain.proposals
        SET status = 'confirmed', ticket_id = %s
        WHERE proposal_id = %s
        """,
        (ticket["ticket_id"], proposal_id),
    )
    return {
        "status": "confirmed",
        "proposal_id": proposal_id,
        "ticket": ticket,
        "idempotent_replay": data.get("idempotent_replay", False),
    }
