"""Сброс экспериментальной БД к одинаковому исходному состоянию (без drop volume)."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.db import ensure_schema
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain

ROOT = Path(__file__).resolve().parent.parent
EVAL_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk_eval",
)
SERVICE_STATE = ROOT / "data" / "service_state.json"


def reset_eval_state() -> dict:
    with psycopg.connect(EVAL_URL, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_domain_schema(conn)
        conn.execute(
            "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
        )
        conn.execute(
            "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
            "domain.accounts, domain.service_statuses, domain.identities CASCADE"
        )
        domain = seed_domain(conn, SERVICE_STATE)
        conn.commit()
    return {"domain": domain, "dialogs_cleared": True}


def main() -> int:
    print(reset_eval_state())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
