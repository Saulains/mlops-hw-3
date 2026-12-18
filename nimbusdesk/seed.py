"""Загрузка data/service_state.json. Не удаляет обращения, созданные после seed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg

from nimbusdesk.db import ensure_schema


def load_service_state(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def seed_domain(conn: psycopg.Connection, path: Path) -> dict[str, int]:
    ensure_schema(conn)
    state = load_service_state(path)

    identities = 0
    for row in state.get("identities", []):
        conn.execute(
            """
            INSERT INTO domain.identities (user_id, tenant_id, role)
            VALUES (%(user_id)s, %(tenant_id)s, %(role)s)
            ON CONFLICT (user_id) DO UPDATE
            SET tenant_id = EXCLUDED.tenant_id, role = EXCLUDED.role
            """,
            row,
        )
        identities += 1

    accounts = 0
    for row in state.get("accounts", []):
        conn.execute(
            """
            INSERT INTO domain.accounts (
                tenant_id, name, plan, region, storage_used_gib, storage_limit_gib
            ) VALUES (
                %(tenant_id)s, %(name)s, %(plan)s, %(region)s,
                %(storage_used_gib)s, %(storage_limit_gib)s
            )
            ON CONFLICT (tenant_id) DO UPDATE SET
                name = EXCLUDED.name,
                plan = EXCLUDED.plan,
                region = EXCLUDED.region,
                storage_used_gib = EXCLUDED.storage_used_gib,
                storage_limit_gib = EXCLUDED.storage_limit_gib
            """,
            row,
        )
        accounts += 1

    statuses = 0
    for row in state.get("service_statuses", []):
        conn.execute(
            """
            INSERT INTO domain.service_statuses (
                service_id, region, status, incident_id, description
            ) VALUES (
                %(service_id)s, %(region)s, %(status)s, %(incident_id)s, %(description)s
            )
            ON CONFLICT (service_id, region) DO UPDATE SET
                status = EXCLUDED.status,
                incident_id = EXCLUDED.incident_id,
                description = EXCLUDED.description
            """,
            row,
        )
        statuses += 1

    tickets_inserted = 0
    tickets_kept = 0
    for row in state.get("tickets", []):
        existing = conn.execute(
            "SELECT ticket_id FROM domain.tickets WHERE ticket_id = %(ticket_id)s",
            row,
        ).fetchone()
        if existing:
            tickets_kept += 1
            continue
        conn.execute(
            """
            INSERT INTO domain.tickets (
                ticket_id, user_id, tenant_id, service_id, subject,
                description, priority, status, from_seed
            ) VALUES (
                %(ticket_id)s, %(user_id)s, %(tenant_id)s, %(service_id)s, %(subject)s,
                %(description)s, %(priority)s, %(status)s, TRUE
            )
            """,
            row,
        )
        tickets_inserted += 1

    # Повторный seed не трогает обращения, созданные не из seed.
    return {
        "identities": identities,
        "accounts": accounts,
        "service_statuses": statuses,
        "tickets_inserted": tickets_inserted,
        "tickets_already_present": tickets_kept,
    }
