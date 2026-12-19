"""SSE, бюджеты, отмена, потеря ответа после записи."""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from app.agent.llm import ScriptedLLM
from app.agent.textutil import ThinkStreamFilter, is_substantive_text, strip_thinking
from app.chat_service import handle_chat, handle_chat_stream
from app.config import Settings, get_settings
from app.confirm import ConfirmError, confirm_proposal
from app.db import connect, ensure_schema
from app.rag.embeddings import FakeEmbedder
from app.storage import dialogs as dialog_store
from app.tools.proposals import create_proposal
from nimbusdesk.auth import Identity
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain
from nimbusdesk import store

SERVICE_STATE = Path(__file__).resolve().parent.parent / "data" / "service_state.json"
ALICE = Identity(user_id="alice", tenant_id="aurora", role="user", token="tok_alice")
ANTON = Identity(user_id="anton", tenant_id="aurora", role="user", token="tok_anton")

requires_db = pytest.mark.requires_db


@pytest.fixture()
def conn():
    connection = connect()
    ensure_schema(connection)
    ensure_domain_schema(connection)
    connection.execute(
        "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
    )
    connection.execute(
        "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
        "domain.accounts, domain.service_statuses, domain.identities CASCADE"
    )
    seed_domain(connection, SERVICE_STATE)
    connection.commit()
    yield connection
    try:
        if not connection.closed:
            connection.execute(
                "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
            )
            connection.execute(
                "TRUNCATE domain.ticket_writes, domain.proposals, domain.tickets CASCADE"
            )
            seed_domain(connection, SERVICE_STATE)
            connection.commit()
            connection.close()
    except Exception:
        pass


class SlowScriptedLLM(ScriptedLLM):
    def __init__(self, responses, delay: float = 0.3) -> None:
        super().__init__(responses)
        self.delay = delay

    def chat_stream(self, messages, *, tools=None):
        time.sleep(self.delay)
        yield from super().chat_stream(messages, tools=tools)


def _settings(**overrides) -> Settings:
    base = get_settings().model_dump()
    base.update(overrides)
    return Settings(**base)


@requires_db
def test_sse_events_and_ttft(conn, tmp_path):
    settings = _settings(tracing_enabled=True, tracing_dir=str(tmp_path))
    llm = ScriptedLLM([{"role": "assistant", "content": "привет"}])
    events = []
    with httpx.Client(base_url=settings.nimbusdesk_url, timeout=30.0) as http:
        for event in handle_chat_stream(
            conn,
            identity=ALICE,
            message="hi",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=True,
        ):
            events.append(event)
    types = [e["type"] for e in events]
    assert "text" in types
    assert types[-1] == "done"
    done = events[-1]
    assert done["status"] == "completed"
    assert done["ttft_ms"] is not None
    assert done["answer"] == "привет"
    traces = list(Path(tmp_path).glob("*.jsonl"))
    assert traces
    text = traces[0].read_text(encoding="utf-8")
    assert "first_text" in text
    assert "request_end" in text


@requires_db
def test_timeout_status(conn):
    settings = _settings(agent_request_timeout_sec=0.05, tracing_enabled=False)
    llm = SlowScriptedLLM([{"role": "assistant", "content": "поздно"}], delay=0.25)
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="slow",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=False,
        )
    assert result["status"] == "timeout"
    messages = dialog_store.list_messages(
        conn, result["dialog_id"], user_id="alice"
    )
    assert messages == []
    locked = conn.execute(
        "SELECT locked_by_request_id FROM dialogs WHERE dialog_id = %s",
        (result["dialog_id"],),
    ).fetchone()
    assert locked["locked_by_request_id"] is None


@requires_db
def test_client_cancel_unlocks_and_skips_history(conn):
    settings = _settings(tracing_enabled=False)
    state = {"cancel": False}

    def cancel_check() -> bool:
        return state["cancel"]

    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "get_account", "arguments": "{}"},
                    }
                ],
            },
            {"role": "assistant", "content": "не должен сохраниться"},
        ]
    )
    final = None
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        for event in handle_chat_stream(
            conn,
            identity=ALICE,
            message="cancel me",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            cancel_check=cancel_check,
            enable_trace=False,
        ):
            if event.get("type") == "tool":
                state["cancel"] = True
            if event.get("type") == "done":
                final = event
    assert final is not None
    assert final["status"] == "cancelled"
    assert dialog_store.list_messages(conn, final["dialog_id"], user_id="alice") == []
    locked = conn.execute(
        "SELECT locked_by_request_id FROM dialogs WHERE dialog_id = %s",
        (final["dialog_id"],),
    ).fetchone()
    assert locked["locked_by_request_id"] is None


@requires_db
def test_lost_response_idempotent_ticket(conn):
    proposal = create_proposal(
        conn,
        identity=ALICE,
        service_id="upload",
        subject="lost-write test",
        description="проверка потери ответа",
        priority="P3",
    )
    conn.commit()
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        with pytest.raises(ConfirmError) as exc:
            confirm_proposal(
                conn,
                proposal_id=proposal["proposal_id"],
                identity=ALICE,
                idempotency_key="lost-key-1",
                http_client=http,
                simulate_lost_response=True,
            )
        assert exc.value.status_code == 502

        tickets_after_lost = conn.execute(
            "SELECT ticket_id FROM domain.tickets WHERE from_seed = FALSE"
        ).fetchall()
        assert len(tickets_after_lost) == 1
        ticket_id = tickets_after_lost[0]["ticket_id"]

        # proposal ещё pending
        row = conn.execute(
            "SELECT status, ticket_id FROM domain.proposals WHERE proposal_id = %s",
            (proposal["proposal_id"],),
        ).fetchone()
        assert row["status"] == "pending"

        recovered = confirm_proposal(
            conn,
            proposal_id=proposal["proposal_id"],
            identity=ALICE,
            idempotency_key="lost-key-1",
            http_client=http,
            simulate_lost_response=False,
        )
        conn.commit()

    assert recovered["ticket"]["ticket_id"] == ticket_id
    assert recovered["idempotent_replay"] is True
    tickets = conn.execute(
        "SELECT ticket_id FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchall()
    assert len(tickets) == 1


@requires_db
def test_ttft_absent_without_text(conn, tmp_path):
    settings = _settings(
        agent_max_steps=1, tracing_enabled=True, tracing_dir=str(tmp_path)
    )
    endless = {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "c",
                "type": "function",
                "function": {"name": "get_account", "arguments": "{}"},
            }
        ],
    }
    llm = ScriptedLLM([endless])
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="only tools",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=True,
        )
    assert result["status"] == "step_limit_exceeded"
    assert result.get("ttft_ms") is None


def test_stream_fragments_keep_spaces_and_newlines():
    fragments = ["Ваш", " тариф", ":", " ", "Team", "\n", "далее"]
    filt = ThinkStreamFilter()
    out = "".join(filt.feed(part) for part in fragments) + filt.flush()
    assert out == "Ваш тариф: Team\nдалее"


def test_think_tags_split_across_chunks():
    filt = ThinkStreamFilter()
    parts = ["Ваш", "<thi", "nk>secret</th", "ink>", " тариф"]
    out = "".join(filt.feed(part) for part in parts) + filt.flush()
    assert out == "Ваш тариф"
    assert "secret" not in out


def test_ttft_ignores_spaces_and_reasoning():
    assert is_substantive_text(" ") is False
    assert is_substantive_text("\n") is False
    assert is_substantive_text("<think>plan</think>") is False
    assert is_substantive_text("Ваш") is True
    assert strip_thinking("  Ваш тариф: Team  ") == "Ваш тариф: Team"


def test_scripted_stream_join_keeps_spaces():
    llm = ScriptedLLM([{"role": "assistant", "content": "Ваш тариф: Team"}])
    pieces = [
        item["content_delta"]
        for item in llm.chat_stream([])
        if "content_delta" in item
    ]
    assert "".join(pieces) == "Ваш тариф: Team"


def _ticket(conn, identity, key, **overrides):
    payload = {
        "service_id": "search",
        "subject": "файл",
        "description": "не находится",
        "priority": "P3",
    }
    payload.update(overrides)
    return store.create_ticket(
        conn, identity=identity, idempotency_key=key, **payload
    )


@requires_db
def test_idempotent_replay_same_ticket(conn):
    first = _ticket(conn, ALICE, "same-action-1")
    conn.commit()
    second = _ticket(conn, ALICE, "same-action-1")
    conn.commit()
    assert first["idempotent_replay"] is False
    assert second["idempotent_replay"] is True
    assert second["ticket"]["ticket_id"] == first["ticket"]["ticket_id"]
    n = conn.execute(
        "SELECT count(*) AS n FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchone()["n"]
    assert n == 1


@requires_db
def test_idempotency_key_content_conflict(conn):
    _ticket(conn, ALICE, "conflict-1")
    conn.commit()
    with pytest.raises(store.IdempotencyConflict):
        _ticket(
            conn,
            ALICE,
            "conflict-1",
            service_id="upload",
            subject="другая тема",
            description="другое описание",
            priority="P2",
        )
    conn.rollback()
    n = conn.execute(
        "SELECT count(*) AS n FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchone()["n"]
    assert n == 1


@requires_db
def test_idempotency_key_isolated_between_users(conn):
    alice = _ticket(conn, ALICE, "shared-key")
    conn.commit()
    with pytest.raises(store.IdempotencyConflict):
        _ticket(conn, ANTON, "shared-key")
    conn.rollback()
    tickets = conn.execute(
        "SELECT user_id, ticket_id FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchall()
    assert len(tickets) == 1
    assert tickets[0]["user_id"] == "alice"
    assert tickets[0]["ticket_id"] == alice["ticket"]["ticket_id"]
