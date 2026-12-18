"""Ручная проверка семантического поиска (реальные эмбеддинги)."""

from __future__ import annotations

import json
import sys

from app.db import connect
from app.rag.search import retrieval_trace, search_knowledge


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("usage: python -m app.search_cli 'запрос'", file=sys.stderr)
        return 1
    query = " ".join(args)
    with connect() as conn:
        hits = search_knowledge(conn, query)
    print(json.dumps(retrieval_trace(hits), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
