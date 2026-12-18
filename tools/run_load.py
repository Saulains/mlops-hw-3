"""Нагрузочный прогон: параллелизм 1 и 4, настоящая LLM."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
EVAL_URL = os.environ.get("EVAL_AGENT_URL", "http://127.0.0.1:8002")
TOKEN = os.environ.get("TOKEN_ALICE", "tok_alice")

QUERIES = [
    "Какой у моей организации тариф?",
    "Есть ли проблема с загрузкой?",
    "Какой лимит файла на Team по документации?",
    "Сколько дней корзина на Team?",
    "Проверь статус обращения T100.",
    "Назови лимит Team для одного файла.",
    "Работает ли auth в нашем регионе?",
    "Сколько версий файла хранит Team?",
    "Можно ли публичные ссылки в Aurora?",
    "Кратко: что такое Retry-After при 429 на Team?",
]


def one_request(client: httpx.Client, text: str, idx: int) -> dict:
    t0 = time.perf_counter()
    try:
        r = client.post(
            f"{EVAL_URL.rstrip('/')}/v1/chat",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"message": text},
            timeout=240.0,
        )
        elapsed = (time.perf_counter() - t0) * 1000
        if r.status_code >= 400:
            return {
                "idx": idx,
                "query": text,
                "ok": False,
                "status_code": r.status_code,
                "error": r.text[:300],
                "duration_ms": round(elapsed, 2),
                "ttft_ms": None,
            }
        data = r.json()
        answer = (data.get("answer") or "").strip()
        ttft = data.get("ttft_ms")
        if not answer:
            ttft = None
        return {
            "idx": idx,
            "query": text,
            "ok": data.get("status") == "completed",
            "status": data.get("status"),
            "request_id": data.get("request_id"),
            "duration_ms": data.get("duration_ms") or round(elapsed, 2),
            "ttft_ms": ttft,
            "answer_len": len(answer),
        }
    except Exception as exc:  # noqa: BLE001
        elapsed = (time.perf_counter() - t0) * 1000
        return {
            "idx": idx,
            "query": text,
            "ok": False,
            "error": str(exc),
            "duration_ms": round(elapsed, 2),
            "ttft_ms": None,
        }


def run_batch(concurrency: int, queries: list[str], label: str) -> dict:
    results: list[dict] = []
    with httpx.Client(trust_env=False, timeout=240.0) as client:
        if concurrency == 1:
            for i, q in enumerate(queries):
                results.append(one_request(client, q, i))
                print(f"  [{label}] {i+1}/{len(queries)} ok={results[-1].get('ok')}", flush=True)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futs = {
                    pool.submit(one_request, client, q, i): i
                    for i, q in enumerate(queries)
                }
                for fut in as_completed(futs):
                    row = fut.result()
                    results.append(row)
                    print(
                        f"  [{label}] done idx={row['idx']} ok={row.get('ok')}",
                        flush=True,
                    )
    results.sort(key=lambda r: r["idx"])
    durations = [r["duration_ms"] for r in results if r.get("duration_ms") is not None]
    ttfts = [r["ttft_ms"] for r in results if r.get("ttft_ms") is not None]
    errors = sum(1 for r in results if not r.get("ok"))
    return {
        "concurrency": concurrency,
        "n": len(results),
        "error_rate": round(errors / max(1, len(results)), 4),
        "median_duration_ms": round(statistics.median(durations), 2) if durations else None,
        "median_ttft_ms": round(statistics.median(ttfts), 2) if ttfts else None,
        "requests": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="baseline")
    parser.add_argument("--warmup", type=int, default=2)
    args = parser.parse_args()

    health = httpx.get(f"{EVAL_URL}/health", timeout=10.0, trust_env=False).json()
    print("health", health)

    with httpx.Client(trust_env=False, timeout=240.0) as client:
        for i in range(args.warmup):
            print(f"warmup {i+1}", flush=True)
            one_request(client, "Какой у меня тариф?", 1000 + i)

    print("load concurrency=1", flush=True)
    p1 = run_batch(1, QUERIES, "p1")
    print("warmup before p4", flush=True)
    with httpx.Client(trust_env=False, timeout=240.0) as client:
        for i in range(args.warmup):
            one_request(client, "Какой у меня тариф?", 2000 + i)
    print("load concurrency=4", flush=True)
    p4 = run_batch(4, QUERIES, "p4")

    out = {
        "version": args.version,
        "model": health.get("llm_model"),
        "embedding_model": health.get("embedding_model"),
        "config_version": health.get("config_version"),
        "prompt_version": health.get("prompt_version"),
        "agent_url": EVAL_URL,
        "queries": QUERIES,
        "warmup": args.warmup,
        "parallelism_1": p1,
        "parallelism_4": p4,
        "environment": {
            "ollama_base": "host.docker.internal:11434/v1",
            "note": "Ollama on Mac host; app-eval in Docker",
        },
    }
    path = ROOT / "reports" / "evidence" / f"load_{args.version}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)
    print(
        "p1",
        p1["median_ttft_ms"],
        p1["median_duration_ms"],
        p1["error_rate"],
    )
    print(
        "p4",
        p4["median_ttft_ms"],
        p4["median_duration_ms"],
        p4["error_rate"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
