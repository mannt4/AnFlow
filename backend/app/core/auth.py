"""JWT authentication, Google OAuth ID-token verification, and dev/sandbox auth dependencies."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, status
from pydantic import BaseModel

from app.core.config import Settings, get_settings


class TokenPayload(BaseModel):
    sub: str
    email: str | None = None
    mode: Literal["user", "sandbox"] = "user"
    exp: int
    iat: int


class GoogleUserClaims(BaseModel):
    sub: str
    email: str
    display_name: str
    email_verified: bool = True


def create_access_token(
    *,
    user_id: uuid.UUID,
    email: str | None = None,
    mode: Literal["user", "sandbox"] = "user",
    settings: Settings | None = None,
    expires_minutes: int | None = None,
) -> tuple[str, int]:
    """Mint a signed HS256 JWT access token and return `(token, expires_in_seconds)`."""
    cfg = settings or get_settings()
    ttl_min = expires_minutes or cfg.jwt_access_token_expire_minutes
    now = datetime.now(UTC)
    exp_dt = now + timedelta(minutes=ttl_min)
    payload = {
        "sub": str(user_id),
        "email": email,
        "mode": mode,
        "iat": int(now.timestamp()),
        "exp": int(exp_dt.timestamp()),
    }
    encoded = jwt.encode(payload, cfg.jwt_secret_key, algorithm=cfg.jwt_algorithm)
    return encoded, ttl_min * 60


def decode_access_token(token: str, *, settings: Settings | None = None) -> TokenPayload:
    """Verify and decode a Bearer JWT access token."""
    cfg = settings or get_settings()
    try:
        raw = jwt.decode(
            token,
            cfg.jwt_secret_key,
            algorithms=[cfg.jwt_algorithm],
            options={"require": ["sub", "exp", "iat"]},
        )
        return TokenPayload.model_validate(raw)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired bearer token: {type(exc).__name__}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def verify_google_id_token(
    id_token: str,
    *,
    settings: Settings | None = None,
) -> GoogleUserClaims:
    """Verify a Google OAuth2 ID token against Google's tokeninfo endpoint."""
    cfg = settings or get_settings()
    if not cfg.google_oauth_client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google OAuth is not configured on this server (missing GOOGLE_OAUTH_CLIENT_ID)",
        )

    async with httpx.AsyncClient(timeout=8.0) as client:
        resp = await client.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Google OAuth ID token",
        )

    data = resp.json()
    aud = str(data.get("aud", ""))
    if aud != cfg.google_oauth_client_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google ID token audience mismatch",
        )

    email = str(data.get("email") or "").strip().lower()
    verified = str(data.get("email_verified", "false")).lower() == "true"
    if not email or not verified:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google account email is missing or unverified",
        )

    return GoogleUserClaims(
        sub=str(data.get("sub", "")),
        email=email,
        display_name=str(data.get("name") or email.split("@", 1)[0])[:120],
        email_verified=True,
    )


async def get_current_user_id(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> uuid.UUID:
    """Resolve authenticated tenant UUID from Bearer JWT (or `X-User-Id` in non-prod dev/test)."""
    if authorization:
        scheme, _, token = authorization.strip().partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Malformed Authorization header; expected 'Bearer <token>'",
                headers={"WWW-Authenticate": "Bearer"},
            )
        claims = decode_access_token(token.strip(), settings=settings)
        try:
            return uuid.UUID(claims.sub)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid user UUID in token subject",
            ) from exc

    if settings.app_env != "production" and settings.allow_dev_header_auth and x_user_id:
        try:
            return uuid.UUID(x_user_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid X-User-Id UUID header",
            ) from exc

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required (provide Authorization: Bearer <token>)",
        headers={"WWW-Authenticate": "Bearer"},
    )
