"""Seed: knowledge + domain state из data/."""

from __future__ import annotations

import json
import sys

from app.config import get_settings
from app.db import connect, ensure_schema
from app.rag.indexer import index_knowledge
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain


def main() -> int:
    settings = get_settings()
    knowledge = settings.resolve_knowledge_path()
    service_state = settings.resolve_service_state_path()
    if not knowledge.is_file():
        print(f"knowledge file not found: {knowledge}", file=sys.stderr)
        return 1
    if not service_state.is_file():
        print(f"service state not found: {service_state}", file=sys.stderr)
        return 1

    with connect() as conn:
        ensure_schema(conn)
        ensure_domain_schema(conn)
        rag_stats = index_knowledge(conn, path=knowledge, settings=settings, commit=False)
        domain_stats = seed_domain(conn, service_state)
        conn.commit()

    print(
        json.dumps(
            {"knowledge": rag_stats, "domain": domain_stats},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
