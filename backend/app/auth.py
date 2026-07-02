from pathlib import Path
from typing import Optional

import jwt
from fastapi import HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings

security = HTTPBearer(auto_error=False)


def _get_secret_or_public_key():
    s = get_settings()
    if s.jwt_secret:
        return s.jwt_secret, "HS256"
    if s.jwt_public_key_path:
        p = Path(s.jwt_public_key_path)
        if p.exists():
            return p.read_text(), "RS256"
    raise ValueError("Either JWT_SECRET or JWT_PUBLIC_KEY_PATH must be set for JWT validation")


def verify_token(credentials: Optional[HTTPAuthorizationCredentials]) -> dict:
    if not credentials or credentials.credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )
    token = credentials.credentials
    try:
        key, algorithm = _get_secret_or_public_key()
        algorithms = [algorithm]
        payload = jwt.decode(
            token,
            key,
            algorithms=algorithms,
            options={"verify_exp": True, "verify_aud": False},
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )


def require_jwt(credentials: Optional[HTTPAuthorizationCredentials] = Security(security)) -> dict:
    return verify_token(credentials)
