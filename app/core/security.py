import base64
import hashlib
import hmac
import secrets
import time
from typing import Optional
import jwt
from fastapi import Header, HTTPException, Security, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from ..config import settings

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash a password using stdlib scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode('ascii')}${base64.b64encode(dk).decode('ascii')}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    try:
        parts = stored_hash.split("$")
        if len(parts) != 3 or parts[0] != "scrypt":
            return False
        salt = base64.b64decode(parts[1])
        expected = base64.b64decode(parts[2])
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def get_current_player_payload(
    auth: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> dict:
    """Require a valid Bearer player JWT and return its decoded payload."""
    if not auth or not auth.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = verify_player_token(auth.credentials.strip())
    if not payload or not payload.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


def verify_admin_key(
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    auth: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> bool:
    """
    Enforce administrator privileges for sensitive endpoints (e.g. music upload, track publishing management).
    Accepts either an 'X-Admin-Key' header or 'Bearer <token>'.
    """
    token = None
    if x_admin_key:
        token = x_admin_key.strip()
    elif auth and auth.credentials:
        token = auth.credentials.strip()

    if not token or token != settings.ADMIN_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authorization required. Invalid or missing X-Admin-Key.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return True


def create_player_token(user_id: str, driver_name: str, expires_in_seconds: int = 86400 * 30) -> str:
    """
    Generate a signed JWT token representing a verified player identity.
    """
    now = int(time.time())
    payload = {
        "sub": user_id,
        "name": driver_name,
        "iat": now,
        "exp": now + expires_in_seconds,
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


def verify_player_token(token: str) -> Optional[dict]:
    """
    Decode and verify a player JWT token. Returns payload or None if invalid/expired.
    """
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=["HS256"])
        return payload
    except Exception:
        return None

