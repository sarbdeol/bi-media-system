"""
Auth & RBAC Service
===================
Handles user registration, login, JWT issuance, and permission checks.

Roles:
  CLIENT       – can only access their assigned villas
  SALES_AGENT  – can access ALL villas
  ADMIN        – full access + user management
"""

from uuid import UUID

import redis as _redis
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app import crud
from app.auth import create_access_token, decode_token, verify_password
from app.config import settings
from app.database import Base, engine, get_db
from app.models import UserRole
from app.schemas import (
    AssignVillaRequest,
    PermissionCheckRequest,
    PermissionCheckResponse,
    TokenResponse,
    UserLogin,
    UserRegister,
    UserResponse,
)

app = FastAPI(title="Auth & RBAC Service", version="1.0.0")
security = HTTPBearer()


def _create_tables_with_retry():
    import time
    from sqlalchemy import text
    for attempt in range(20):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            Base.metadata.create_all(bind=engine)
            print("Auth DB tables ready.")
            return
        except Exception as e:
            print(f"Auth DB not ready (attempt {attempt+1}/20): {e}")
            time.sleep(3)
    print("WARNING: Could not connect to auth_db after retries.")


@app.on_event("startup")
def startup():
    # Run DB init in background thread so uvicorn starts accepting
    # connections immediately instead of blocking during DB retry
    import threading
    t = threading.Thread(target=_create_tables_with_retry, daemon=True)
    t.start()
redis_client = _redis.from_url(settings.REDIS_URL, decode_responses=True)

# ─────────────────────────────────────────────────────────────────────
# Dependency: get current user from JWT
# ─────────────────────────────────────────────────────────────────────

def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    token = credentials.credentials

    # Check token revocation (logout blacklist)
    if redis_client.get(f"revoked_token:{token}"):
        raise HTTPException(status_code=401, detail="Token has been revoked")

    payload = decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    user = crud.get_user_by_id(db, UUID(payload["sub"]))
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    return user


def require_admin(current_user=Depends(get_current_user)):
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user


# ─────────────────────────────────────────────────────────────────────
# Public endpoints
# ─────────────────────────────────────────────────────────────────────

@app.post("/auth/register", response_model=UserResponse, status_code=201)
def register(data: UserRegister, db: Session = Depends(get_db)):
    if crud.get_user_by_email(db, data.email):
        raise HTTPException(status_code=409, detail="Email already registered")
    user = crud.create_user(db, data)
    villas = crud.get_user_villa_ids(db, user.id)
    result = UserResponse.model_validate(user)
    result.assigned_villas = villas
    return result


@app.post("/auth/login", response_model=TokenResponse)
def login(data: UserLogin, db: Session = Depends(get_db)):
    user = crud.get_user_by_email(db, data.email)
    if not user or not verify_password(data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is deactivated")

    villas = crud.get_user_villa_ids(db, user.id)
    token, expires_in = create_access_token(
        user_id=str(user.id),
        email=user.email,
        role=user.role.value,
        assigned_villas=villas,
    )
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user_id=str(user.id),
        role=user.role.value,
    )


@app.post("/auth/logout")
def logout(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Blacklist the token in Redis until it naturally expires."""
    token = credentials.credentials
    payload = decode_token(token)
    if payload:
        ttl = payload["exp"] - int(__import__("time").time())
        if ttl > 0:
            redis_client.setex(f"revoked_token:{token}", ttl, "1")
    return {"message": "Logged out successfully"}


# ─────────────────────────────────────────────────────────────────────
# Internal / service-to-service endpoints (no auth required –
# protected by network policy in production)
# ─────────────────────────────────────────────────────────────────────

@app.post("/auth/verify-token")
def verify_token(body: dict):
    """Called by other services to validate a JWT and return claims."""
    token = body.get("token")
    if not token:
        raise HTTPException(status_code=400, detail="Token required")

    if redis_client.get(f"revoked_token:{token}"):
        return {"valid": False, "reason": "Token revoked"}

    payload = decode_token(token)
    if not payload:
        return {"valid": False, "reason": "Invalid or expired token"}

    return {
        "valid": True,
        "user_id": payload["sub"],
        "email": payload["email"],
        "role": payload["role"],
        "assigned_villas": payload.get("assigned_villas", []),
    }


@app.post("/auth/check-permission", response_model=PermissionCheckResponse)
def check_permission(data: PermissionCheckRequest, db: Session = Depends(get_db)):
    """Called by Media Service to verify villa access."""
    allowed, reason = crud.check_villa_permission(db, UUID(data.user_id), data.villa_id)
    user = crud.get_user_by_id(db, UUID(data.user_id))
    return PermissionCheckResponse(
        allowed=allowed,
        reason=reason,
        role=user.role.value if user else "UNKNOWN",
    )


# ─────────────────────────────────────────────────────────────────────
# Protected endpoints
# ─────────────────────────────────────────────────────────────────────

@app.get("/auth/me", response_model=UserResponse)
def me(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    villas = crud.get_user_villa_ids(db, current_user.id)
    result = UserResponse.model_validate(current_user)
    result.assigned_villas = villas
    return result


@app.post("/auth/assign-villa")
def assign_villa(
    data: AssignVillaRequest,
    db: Session = Depends(get_db),
    admin=Depends(require_admin),
):
    """Admins assign a villa to a CLIENT user."""
    target = crud.get_user_by_id(db, data.user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    crud.assign_villa_to_user(db, data.user_id, data.villa_id, assigned_by=admin.id)
    return {"message": f"Villa {data.villa_id} assigned to user {data.user_id}"}


@app.get("/health")
def health():
    return {"status": "healthy", "service": "auth-service"}