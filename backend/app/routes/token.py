"""
OAuth2-style client credentials token issuance for machine-to-machine callers.

External clients POST /api/auth/token with grant_type=client_credentials and valid
API_CLIENT_ID / API_CLIENT_SECRET; receive a short-lived JWT usable as
Authorization: Bearer on /api/chat and other protected routes.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Form, HTTPException, status
from pydantic import BaseModel, Field

from app.config import get_settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


class TokenResponse(BaseModel):
    access_token: str = Field(..., description="JWT for Authorization: Bearer")
    token_type: str = Field(default="Bearer", description="Token type (always Bearer)")
    expires_in: int = Field(..., description="Seconds until access_token expires")


def _constant_time_str_eq(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


@router.post(
    "/token",
    summary="Obtain access token (client credentials)",
    description=(
        "Machine-to-machine token endpoint. Send **application/x-www-form-urlencoded** "
        "body with `grant_type=client_credentials`, `client_id`, and `client_secret` "
        "matching server configuration. Returns a JWT signed with the same secret as "
        "other API tokens (`JWT_SECRET`).\n\n"
        "Usage flow:\n"
        "1. POST this endpoint to get `access_token`.\n"
        "2. Call protected endpoints (for example `POST /api/chat`) with "
        "`Authorization: Bearer <access_token>`.\n"
        "3. Use the same Bearer token with `/api/chat/conversations`, "
        "`/api/chat/messages`, and `/api/export/csv`.\n\n"
        "Disabled when `API_CLIENT_ID` or `API_CLIENT_SECRET` is unset."
    ),
    response_model=TokenResponse,
    responses={
        200: {"description": "New access token."},
        401: {"description": "Invalid client_id or client_secret."},
        400: {"description": "Invalid grant_type or missing fields."},
        503: {"description": "Token issuance not configured on server."},
    },
)
def issue_access_token(
    grant_type: str = Form(
        ...,
        description="Must be `client_credentials`",
    ),
    client_id: str = Form(..., description="Configured API client id"),
    client_secret: str = Form(..., description="Configured API client secret"),
):
    if (grant_type or "").strip() != "client_credentials":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="unsupported_grant_type",
        )

    s = get_settings()
    if not (s.jwt_secret or "").strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="JWT signing is not configured (JWT_SECRET)",
        )

    expected_id = (s.api_client_id or "").strip()
    expected_secret = (s.api_client_secret or "").strip()
    if not expected_id or not expected_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API client credentials are not configured (API_CLIENT_ID, API_CLIENT_SECRET)",
        )

    cid = (client_id or "").strip()
    csec = client_secret or ""
    if not _constant_time_str_eq(cid, expected_id) or not _constant_time_str_eq(
        csec, expected_secret
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_client",
        )

    ttl = max(60, int(s.access_token_ttl_seconds or 3600))
    now = datetime.now(timezone.utc)
    payload = {
        "sub": cid,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "scope": "api",
    }
    raw = jwt.encode(payload, s.jwt_secret, algorithm="HS256")
    token = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return TokenResponse(access_token=token, expires_in=ttl)
