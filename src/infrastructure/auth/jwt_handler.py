import jwt
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import HTTPException

from core.config import settings

def create_jwt(user_id: UUID, role: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),
        "role": role,
        "exp": expire,
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)

CONFIRM_EMAIL = "confirm-email"  # With an audience a token is never accepted as a session.

def create_confirmation_token(profile_id: UUID, email: str) -> str:
    payload = {"sub": str(profile_id), "email": email, "aud": CONFIRM_EMAIL, "exp": datetime.now(timezone.utc) + timedelta(hours=48)}
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)

def read_confirmation_token(token: str) -> tuple[UUID, str] | None:
    """The account and address that a link belongs to, or None when it is too old or not ours."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM], audience=CONFIRM_EMAIL)
        return UUID(payload["sub"]), payload["email"]
    except (jwt.InvalidTokenError, KeyError, ValueError):
        return None

def decode_jwt(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token has expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
