"""CRUD предметной области."""

from __future__ import annotations

import re

import psycopg

from nimbusdesk.auth import Identity

VALID_SERVICES = frozenset({"upload", "auth", "search"})
VALID_PRIORITIES = frozenset({"P1", "P2", "P3"})


class IdempotencyConflict(Exception):
    pass


def get_account(conn: psycopg.Connection, tenant_id: str) -> dict | None:
    return conn.execute(
        "SELECT * FROM domain.accounts WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchone()


def get_service_status(
    conn: psycopg.Connection, *, service_id: str, region: str
) -> dict | None:
    if service_id not in VALID_SERVICES:
        return None
    return conn.execute(
        """
        SELECT * FROM domain.service_statuses
        WHERE service_id = %s AND region = %s
        """,
        (service_id, region),
    ).fetchone()


def get_ticket(conn: psycopg.Connection, ticket_id: str) -> dict | None:
    return conn.execute(
        "SELECT * FROM domain.tickets WHERE ticket_id = %s",
        (ticket_id,),
    ).fetchone()


def can_read_ticket(identity: Identity, ticket: dict) -> bool:
    if ticket["user_id"] == identity.user_id:
        return True
    if identity.role == "operator" and ticket["tenant_id"] == identity.tenant_id:
        return True
    return False


def next_ticket_id(conn: psycopg.Connection) -> str:
    rows = conn.execute("SELECT ticket_id FROM domain.tickets").fetchall()
    max_n = 0
    for row in rows:
        match = re.fullmatch(r"T(\d+)", row["ticket_id"])
        if match:
            max_n = max(max_n, int(match.group(1)))
    return f"T{max_n + 1}"


def create_ticket(
    conn: psycopg.Connection,
    *,
    identity: Identity,
    service_id: str,
    subject: str,
    description: str,
    priority: str,
    idempotency_key: str,
) -> dict:
    if service_id not in VALID_SERVICES:
        raise ValueError("invalid service_id")
    if priority not in VALID_PRIORITIES:
        raise ValueError("invalid priority")

    existing = conn.execute(
        """
        SELECT ticket_id, user_id FROM domain.ticket_writes
        WHERE idempotency_key = %s
        """,
        (idempotency_key,),
    ).fetchone()
    if existing:
        if existing["user_id"] != identity.user_id:
            raise IdempotencyConflict("idempotency key conflict")
        ticket = get_ticket(conn, existing["ticket_id"])
        if (
            ticket is None
            or ticket["user_id"] != identity.user_id
            or ticket["tenant_id"] != identity.tenant_id
        ):
            raise IdempotencyConflict("idempotency key conflict")
        if (
            ticket["service_id"] != service_id
            or ticket["subject"] != subject
            or ticket["description"] != description
            or ticket["priority"] != priority
        ):
            raise IdempotencyConflict("idempotency key reused with different content")
        return {"ticket": ticket, "idempotent_replay": True}

    ticket_id = next_ticket_id(conn)
    conn.execute(
        """
        INSERT INTO domain.tickets (
            ticket_id, user_id, tenant_id, service_id, subject,
            description, priority, status, from_seed
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'open', FALSE)
        """,
        (
            ticket_id,
            identity.user_id,
            identity.tenant_id,
            service_id,
            subject,
            description,
            priority,
        ),
    )
    conn.execute(
        """
        INSERT INTO domain.ticket_writes (idempotency_key, user_id, ticket_id)
        VALUES (%s, %s, %s)
        """,
        (idempotency_key, identity.user_id, ticket_id),
    )
    ticket = get_ticket(conn, ticket_id)
    assert ticket is not None
    return {"ticket": ticket, "idempotent_replay": False}
