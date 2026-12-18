"""Токены → личность. AUTH_TOKENS (JSON) или TOKEN_<USER>."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_bearer = HTTPBearer(auto_error=False)

_DEFAULT_USERS = (
    ("alice", "aurora", "user"),
    ("anton", "aurora", "user"),
    ("olga", "aurora", "operator"),
    ("boris", "borealis", "user"),
)


@dataclass(frozen=True)
class Identity:
    user_id: str
    tenant_id: str
    role: str
    token: str


def token_map() -> dict[str, dict[str, str]]:
    raw = os.environ.get("AUTH_TOKENS", "").strip()
    if raw:
        data = json.loads(raw)
        return {str(k): dict(v) for k, v in data.items()}

    result: dict[str, dict[str, str]] = {}
    for user_id, tenant_id, role in _DEFAULT_USERS:
        token = os.environ.get(f"TOKEN_{user_id.upper()}", f"tok_{user_id}").strip()
        result[token] = {
            "user_id": user_id,
            "tenant_id": tenant_id,
            "role": role,
        }
    return result


def resolve_token(token: str) -> Identity:
    meta = token_map().get(token)
    if not meta:
        raise HTTPException(status_code=401, detail="invalid token")
    return Identity(
        user_id=meta["user_id"],
        tenant_id=meta["tenant_id"],
        role=meta["role"],
        token=token,
    )


def require_identity(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> Identity:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="missing bearer token")
    return resolve_token(credentials.credentials)
