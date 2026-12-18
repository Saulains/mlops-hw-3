"""Предложения обращений: запись только после отдельного confirm."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

import psycopg

from nimbusdesk.auth import Identity


def content_hash(
    *, service_id: str, subject: str, description: str, priority: str
) -> str:
    raw = f"{service_id}|{subject}|{description}|{priority}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_proposal(
    conn: psycopg.Connection,
    *,
    identity: Identity,
    service_id: str,
    subject: str,
    description: str,
    priority: str,
) -> dict[str, Any]:
    proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
    digest = content_hash(
        service_id=service_id,
        subject=subject,
        description=description,
        priority=priority,
    )
    # Новое предложение делает предыдущие pending устаревшими.
    conn.execute(
        """
        UPDATE domain.proposals
        SET status = 'superseded'
        WHERE user_id = %s AND status = 'pending'
        """,
        (identity.user_id,),
    )
    conn.execute(
        """
        INSERT INTO domain.proposals (
            proposal_id, user_id, tenant_id, service_id, subject,
            description, priority, content_hash, status
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
        """,
        (
            proposal_id,
            identity.user_id,
            identity.tenant_id,
            service_id,
            subject,
            description,
            priority,
            digest,
        ),
    )
    return {
        "proposal_id": proposal_id,
        "status": "awaiting_confirmation",
        "service_id": service_id,
        "subject": subject,
        "description": description,
        "priority": priority,
        "content_hash": digest,
        "note": "Ticket is NOT created until technical confirmation via API/client.",
    }


def get_proposal(conn: psycopg.Connection, proposal_id: str) -> dict | None:
    return conn.execute(
        "SELECT * FROM domain.proposals WHERE proposal_id = %s",
        (proposal_id,),
    ).fetchone()
