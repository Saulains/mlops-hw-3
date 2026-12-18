"""CLI: chat, stream, confirm, диалоги и память."""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx


def _print(response: httpx.Response) -> int:
    try:
        payload = response.json()
    except Exception:
        print(response.text)
        return 1 if not response.is_success else 0
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if response.is_success else 1


def _stream_chat(client: httpx.Client, base: str, headers: dict, body: dict) -> int:
    with client.stream(
        "POST", f"{base}/v1/chat/stream", headers=headers, json=body
    ) as response:
        if response.status_code >= 400:
            print(response.read().decode("utf-8", errors="replace"))
            return 1
        event = "message"
        data_lines: list[str] = []
        for line in response.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
            elif line == "" and data_lines:
                payload = json.loads("\n".join(data_lines))
                data_lines = []
                if event == "text":
                    sys.stdout.write(payload.get("text") or "")
                    sys.stdout.flush()
                elif event == "tool":
                    print(
                        f"\n[tool] {payload.get('tool')} "
                        f"ok={((payload.get('result') or {}).get('ok'))}",
                        file=sys.stderr,
                    )
                elif event == "status":
                    print(f"\n[status] {payload.get('status')}", file=sys.stderr)
                elif event == "done":
                    print()  # newline after streamed text
                    print(
                        json.dumps(
                            {
                                k: payload.get(k)
                                for k in (
                                    "status",
                                    "dialog_id",
                                    "request_id",
                                    "steps",
                                    "sources",
                                    "ttft_ms",
                                    "duration_ms",
                                )
                                if k in payload
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0 if payload.get("status") == "completed" else 1
                event = "message"
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NimbusDesk agent client")
    parser.add_argument(
        "command",
        choices=[
            "chat",
            "stream",
            "confirm",
            "dialogs",
            "history",
            "remember",
            "forget",
            "memory-search",
        ],
    )
    parser.add_argument("--token", default=os.environ.get("TOKEN_ALICE", "tok_alice"))
    parser.add_argument(
        "--base", default=os.environ.get("AGENT_URL", "http://127.0.0.1:8000")
    )
    parser.add_argument("--dialog", default=None, help="dialog_id for chat/history")
    parser.add_argument("--key", default="demo-confirm", help="idempotency key")
    parser.add_argument(
        "--simulate-lost",
        action="store_true",
        help="confirm: симулировать потерю HTTP-ответа после записи",
    )
    parser.add_argument("args", nargs="*", help="command arguments")
    ns = parser.parse_args(argv)

    headers = {"Authorization": f"Bearer {ns.token}"}
    base = ns.base.rstrip("/")

    # trust_env=False: локальный стенд не должен уходить в HTTP(S)_PROXY.
    with httpx.Client(timeout=180.0, trust_env=False) as client:
        if ns.command in {"chat", "stream"}:
            if not ns.args:
                print(f"usage: {ns.command} [--dialog ID] MESSAGE", file=sys.stderr)
                return 1
            body = {"message": " ".join(ns.args)}
            if ns.dialog:
                body["dialog_id"] = ns.dialog
            if ns.command == "stream":
                return _stream_chat(client, base, headers, body)
            return _print(client.post(f"{base}/v1/chat", headers=headers, json=body))

        if ns.command == "confirm":
            if not ns.args:
                print("usage: confirm PROPOSAL_ID", file=sys.stderr)
                return 1
            return _print(
                client.post(
                    f"{base}/v1/proposals/{ns.args[0]}/confirm",
                    headers=headers,
                    json={
                        "idempotency_key": ns.key,
                        "simulate_lost_response": ns.simulate_lost,
                    },
                )
            )

        if ns.command == "dialogs":
            return _print(client.get(f"{base}/v1/dialogs", headers=headers))

        if ns.command == "history":
            dialog_id = ns.dialog or (ns.args[0] if ns.args else None)
            if not dialog_id:
                print("usage: history --dialog ID", file=sys.stderr)
                return 1
            return _print(
                client.get(f"{base}/v1/dialogs/{dialog_id}/messages", headers=headers)
            )

        if ns.command == "remember":
            if len(ns.args) < 2:
                print("usage: remember KEY VALUE...", file=sys.stderr)
                return 1
            key, value = ns.args[0], " ".join(ns.args[1:])
            return _print(
                client.post(
                    f"{base}/v1/memory",
                    headers=headers,
                    json={"memory_key": key, "value": value},
                )
            )

        if ns.command == "forget":
            if not ns.args:
                print("usage: forget KEY", file=sys.stderr)
                return 1
            return _print(
                client.delete(f"{base}/v1/memory/{ns.args[0]}", headers=headers)
            )

        if ns.command == "memory-search":
            if not ns.args:
                print("usage: memory-search QUERY", file=sys.stderr)
                return 1
            return _print(
                client.get(
                    f"{base}/v1/memory/search",
                    headers=headers,
                    params={"q": " ".join(ns.args)},
                )
            )

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
