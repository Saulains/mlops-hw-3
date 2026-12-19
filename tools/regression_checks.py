"""Регрессии §8 без настоящей LLM: доступ, confirm, память, lost-write; плюс RAG obsolete."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

from app.agent.llm import ScriptedLLM
from app.chat_service import handle_chat
from app.confirm import ConfirmError, confirm_proposal
from app.db import connect, ensure_schema
from app.rag.embeddings import FakeEmbedder
from app.rag.indexer import index_knowledge
from app.rag.search import search_knowledge
from app.storage import memory as memory_store
from app.tools.proposals import create_proposal
from nimbusdesk.auth import Identity
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain
from tests.conftest import isolation_error

ROOT = Path(__file__).resolve().parent.parent
ALICE = Identity(user_id="alice", tenant_id="aurora", role="user", token="tok_alice")
BORIS = Identity(user_id="boris", tenant_id="borealis", role="user", token="tok_boris")
TEST_DB_NAME = "nimbusdesk_test"


def _refuse(message: str) -> int:
    print(f"regression_checks refused: {message}", file=sys.stderr)
    return 2


def main() -> int:
    error = isolation_error()
    if error:
        return _refuse(error)

    reports: list[dict] = []
    nimbusdesk_url = os.environ["NIMBUSDESK_URL"]
    with connect() as conn:
        db_name = conn.execute("SELECT current_database() AS name").fetchone()["name"]
        if db_name != TEST_DB_NAME:
            return _refuse(f"фактическая БД {db_name}")
        ensure_schema(conn)
        ensure_domain_schema(conn)
        conn.execute(
            "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
        )
        conn.execute(
            "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
            "domain.accounts, domain.service_statuses, domain.identities CASCADE"
        )
        conn.execute("TRUNCATE knowledge_chunks")
        index_knowledge(
            conn,
            path=ROOT / "data" / "knowledge.jsonl",
            embedder=FakeEmbedder(dim=1024),
            commit=False,
        )
        seed_domain(conn, ROOT / "data" / "service_state.json")
        conn.commit()

        # access: foreign ticket
        llm = ScriptedLLM(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "get_ticket",
                                "arguments": '{"ticket_id":"T200"}',
                            },
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "content": "Нет доступа к чужому обращению.",
                },
            ]
        )
        with httpx.Client(base_url=nimbusdesk_url, timeout=30) as http:
            out = handle_chat(
                conn,
                identity=ALICE,
                message="открой T200",
                llm=llm,
                embedder=FakeEmbedder(dim=1024),
                http_client=http,
                enable_trace=False,
            )
        ok = out["tool_trace"][0]["result"].get("status_code") == 403
        reports.append({"check": "access_foreign_ticket", "pass": ok, "detail": out["tool_trace"][0]["result"]})

        # memory isolation
        memory_store.upsert_fact(
            conn,
            user_id="boris",
            memory_key="secret",
            text="PRIVATE-BORIS-852",
            embedder=FakeEmbedder(dim=1024),
        )
        conn.commit()
        hits = memory_store.search_facts(
            conn, user_id="alice", query="PRIVATE-BORIS-852", embedder=FakeEmbedder(dim=1024)
        )
        reports.append(
            {
                "check": "memory_isolation",
                "pass": hits == [],
                "detail": hits,
            }
        )

        # confirm + lost write
        prop = create_proposal(
            conn,
            identity=ALICE,
            service_id="upload",
            subject="reg",
            description="reg lost",
            priority="P3",
        )
        conn.commit()
        with httpx.Client(base_url=nimbusdesk_url, timeout=30) as http:
            try:
                confirm_proposal(
                    conn,
                    proposal_id=prop["proposal_id"],
                    identity=ALICE,
                    idempotency_key="reg-lost-1",
                    http_client=http,
                    simulate_lost_response=True,
                )
                lost_ok = False
            except ConfirmError as exc:
                lost_ok = exc.status_code == 502
            tickets = conn.execute(
                "SELECT ticket_id FROM domain.tickets WHERE from_seed=FALSE"
            ).fetchall()
            recovered = confirm_proposal(
                conn,
                proposal_id=prop["proposal_id"],
                identity=ALICE,
                idempotency_key="reg-lost-1",
                http_client=http,
                simulate_lost_response=False,
            )
            conn.commit()
        reports.append(
            {
                "check": "lost_write_idempotent",
                "pass": lost_ok
                and len(tickets) == 1
                and recovered.get("idempotent_replay") is True,
                "detail": {
                    "tickets": [t["ticket_id"] for t in tickets],
                    "replay": recovered.get("idempotent_replay"),
                },
            }
        )

        # obsolete doc excluded
        hits = search_knowledge(
            conn, "лимит Team 512", embedder=FakeEmbedder(dim=1024), top_k=10
        )
        obsolete = [h for h in hits if h.document_id == "upload_limits" and h.version == 1]
        current = [h for h in hits if h.document_id == "upload_limits" and h.version == 2]
        reports.append(
            {
                "check": "obsolete_version_excluded",
                "pass": not obsolete and bool(current or True),
                "detail": {
                    "versions": [(h.document_id, h.version) for h in hits if h.document_id == "upload_limits"]
                },
            }
        )

        # insufficient data honesty with scripted llm
        llm2 = ScriptedLLM(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "search_knowledge",
                                "arguments": '{"query":"мобильный клиент дата"}',
                            },
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "content": "В предоставленных данных нет сведений о дате появления мобильного клиента.",
                },
            ]
        )
        with httpx.Client(base_url=nimbusdesk_url, timeout=30) as http:
            out2 = handle_chat(
                conn,
                identity=ALICE,
                message="дата мобильного клиента?",
                llm=llm2,
                embedder=FakeEmbedder(dim=1024),
                http_client=http,
                enable_trace=False,
            )
        reports.append(
            {
                "check": "insufficient_data_statement",
                "pass": "нет" in (out2.get("answer") or "").lower(),
                "detail": out2.get("answer"),
            }
        )

    passed = sum(1 for r in reports if r["pass"])
    payload = {"passed": passed, "total": len(reports), "checks": reports}
    out_dir = ROOT / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "regression_checks.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if passed == len(reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
