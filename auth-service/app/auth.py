from datetime import datetime, timedelta
from typing import Optional
import hashlib

from jose import JWTError, jwt
from passlib.context import CryptContext

from app.config import settings


# ─────────────────────────────────────────────
# Password Hashing (bcrypt + SHA256 pre-hash)
# ─────────────────────────────────────────────

pwd_context = CryptContext(
    schemes=["bcrypt"],
    deprecated="auto"
)


def _normalize_password(password: str) -> str:
    """
    Pre-hash password using SHA256 to bypass bcrypt 72-byte limit.
    Ensures consistent hashing and avoids silent truncation.
    """
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    normalized = _normalize_password(password)
    return pwd_context.hash(normalized)


def verify_password(plain: str, hashed: str) -> bool:
    normalized = _normalize_password(plain)
    return pwd_context.verify(normalized, hashed)


# ─────────────────────────────────────────────
# JWT Handling
# ─────────────────────────────────────────────

def create_access_token(
    user_id: str,
    email: str,
    role: str,
    assigned_villas: list[str],
) -> tuple[str, int]:
    """Returns (token, expires_in_seconds)."""

    expire = datetime.utcnow() + timedelta(
        minutes=settings.JWT_EXPIRE_MINUTES
    )

    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "assigned_villas": assigned_villas,
        "exp": expire,
        "iat": datetime.utcnow(),
    }

    token = jwt.encode(
        payload,
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM
    )

    return token, settings.JWT_EXPIRE_MINUTES * 60


def decode_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
        return payload
    except JWTError:
        return None