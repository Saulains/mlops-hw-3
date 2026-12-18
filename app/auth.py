"""Доверенная идентичность для агента (те же токены, что у NimbusDesk)."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from nimbusdesk.auth import Identity, resolve_token

_bearer = HTTPBearer(auto_error=False)


def require_identity(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> Identity:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="missing bearer token")
    return resolve_token(credentials.credentials)


IdentityDep = Depends(require_identity)
