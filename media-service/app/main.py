"""
Media Service
=============
Handles all media operations: upload, versioning, access control,
duplicate prevention, access logging, and presigned download URLs.

Key design decisions:
  - SHA-256 hash checked BEFORE writing to storage → zero duplicate bytes
  - Every upload creates a new MediaVersion (full history preserved)
  - Access control delegated to Auth Service via internal HTTP call
  - All access events logged to AccessLog table (immutable audit trail)
  - Downloads served via presigned MinIO URLs (no media bytes through service)
  - Redis pub/sub notifies Sync & Notification services on new uploads
"""

import json
from uuid import UUID

import httpx
import redis as _redis
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import Base, engine, get_db
from app.models import AccessLog, MediaAsset, MediaType, MediaVersion
from app.storage import (
    build_storage_key,
    compute_sha256,
    delete_object,
    generate_presigned_download_url,
    upload_file,
)

app = FastAPI(title="Media Service", version="1.0.0")


def _create_tables_with_retry(retries: int = 10, delay: float = 3.0):
    import time
    from sqlalchemy import text
    for attempt in range(retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            Base.metadata.create_all(bind=engine)
            print("Media DB tables ready.")
            return
        except Exception as e:
            print(f"Media DB not ready (attempt {attempt+1}/{retries}): {e}")
            time.sleep(delay)
    raise RuntimeError("Could not connect to media_db after retries.")


@app.on_event("startup")
def startup():
    _create_tables_with_retry()


redis_client = _redis.from_url(settings.REDIS_URL, decode_responses=True)

MAX_BYTES = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024


# ─────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────

def _verify_token(token: str) -> dict:
    """Call Auth Service to validate JWT and return claims."""
    try:
        resp = httpx.post(
            f"{settings.AUTH_SERVICE_URL}/auth/verify-token",
            json={"token": token},
            timeout=5,
        )
        data = resp.json()
        if not data.get("valid"):
            raise HTTPException(status_code=401, detail=data.get("reason", "Invalid token"))
        return data
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Auth service unavailable")


def _check_permission(user_id: str, villa_id: str) -> dict:
    """Call Auth Service to check RBAC permission for a villa."""
    try:
        resp = httpx.post(
            f"{settings.AUTH_SERVICE_URL}/auth/check-permission",
            json={"user_id": user_id, "villa_id": villa_id},
            timeout=5,
        )
        return resp.json()
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Auth service unavailable")


def _get_claims(request: Request) -> dict:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = auth_header.split(" ", 1)[1]
    return _verify_token(token)


def _require_villa_access(claims: dict, villa_id: str) -> None:
    perm = _check_permission(claims["user_id"], villa_id)
    if not perm.get("allowed"):
        raise HTTPException(status_code=403, detail=perm.get("reason", "Access denied"))


def _log_access(
    db: Session,
    asset: MediaAsset,
    version: MediaVersion | None,
    user_id: str,
    role: str,
    action: str,
    request: Request,
) -> None:
    log = AccessLog(
        asset_id=asset.id,
        version_id=version.id if version else None,
        user_id=user_id,
        user_role=role,
        villa_id=asset.villa_id,
        action=action,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    db.add(log)
    db.commit()


def _publish_event(event_type: str, payload: dict) -> None:
    """Publish to Redis for Sync & Notification services."""
    redis_client.publish("media_events", json.dumps({"type": event_type, **payload}))


def _next_version_number(db: Session, asset_id: UUID) -> int:
    from sqlalchemy import func
    max_v = (
        db.query(func.max(MediaVersion.version_number))
        .filter(MediaVersion.asset_id == asset_id)
        .scalar()
    )
    return (max_v or 0) + 1


# ─────────────────────────────────────────────────────────────────────
# Upload endpoint
# ─────────────────────────────────────────────────────────────────────

@app.post("/media/upload", status_code=201)
async def upload_media(
    request: Request,
    villa_id: str = Form(...),
    name: str = Form(...),
    media_type: str = Form(...),
    description: str = Form(""),
    asset_id: str = Form(None, description="Provide to add a new version to existing asset"),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """
    Upload media for a villa.
    - Only SALES_AGENT / ADMIN can upload (clients are read-only).
    - Duplicate files (identical SHA-256) are rejected.
    - Each upload auto-increments the version number.
    """
    claims = _get_claims(request)
    if claims["role"] not in ("SALES_AGENT", "ADMIN"):
        raise HTTPException(status_code=403, detail="Only agents and admins can upload media")

    _require_villa_access(claims, villa_id)

    # Read file and enforce size limit
    data = await file.read()
    if len(data) > MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum size of {settings.MAX_UPLOAD_SIZE_MB} MB",
        )

    # ── Duplicate prevention ──────────────────────────────────────────
    file_hash = compute_sha256(data)
    existing_version = (
        db.query(MediaVersion).filter(MediaVersion.sha256_hash == file_hash).first()
    )
    if existing_version:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "Duplicate file: identical content already exists",
                "existing_version_id": str(existing_version.id),
                "existing_asset_id": str(existing_version.asset_id),
                "sha256": file_hash,
            },
        )

    # ── Get or create MediaAsset ──────────────────────────────────────
    if asset_id:
        asset = db.query(MediaAsset).filter(
            MediaAsset.id == UUID(asset_id),
            MediaAsset.villa_id == villa_id,
        ).first()
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found for this villa")
    else:
        asset = MediaAsset(
            villa_id=villa_id,
            name=name,
            media_type=MediaType(media_type.upper()),
            description=description,
            created_by=claims["user_id"],
        )
        db.add(asset)
        db.flush()  # get asset.id before version

    # ── Create version ────────────────────────────────────────────────
    version_num = _next_version_number(db, asset.id)
    storage_key = build_storage_key(villa_id, str(asset.id), version_num, file.filename)

    # Mark previous versions as not current
    db.query(MediaVersion).filter(
        MediaVersion.asset_id == asset.id,
        MediaVersion.is_current == True,
    ).update({"is_current": False})

    version = MediaVersion(
        asset_id=asset.id,
        version_number=version_num,
        file_name=file.filename,
        file_size_bytes=len(data),
        mime_type=file.content_type or "application/octet-stream",
        sha256_hash=file_hash,
        storage_key=storage_key,
        is_current=True,
        uploaded_by=claims["user_id"],
    )
    db.add(version)

    # ── Store in MinIO ────────────────────────────────────────────────
    upload_file(data, storage_key, file.content_type or "application/octet-stream")

    db.commit()
    db.refresh(version)

    # ── Log & publish ─────────────────────────────────────────────────
    _log_access(db, asset, version, claims["user_id"], claims["role"], "UPLOAD", request)
    _publish_event("media.uploaded", {
        "asset_id": str(asset.id),
        "version_id": str(version.id),
        "villa_id": villa_id,
        "version_number": version_num,
        "file_size_bytes": len(data),
        "uploaded_by": claims["user_id"],
    })

    return {
        "asset_id": str(asset.id),
        "version_id": str(version.id),
        "version_number": version_num,
        "sha256": file_hash,
        "storage_key": storage_key,
        "message": "Upload successful",
    }


# ─────────────────────────────────────────────────────────────────────
# Download endpoint
# ─────────────────────────────────────────────────────────────────────

@app.get("/media/{asset_id}/download")
def download_media(
    asset_id: str,
    request: Request,
    version: int = None,
    expires_minutes: int = 60,
    db: Session = Depends(get_db),
):
    """
    Returns a presigned download URL valid for `expires_minutes`.
    Media bytes never pass through this service.
    """
    claims = _get_claims(request)

    asset = db.query(MediaAsset).filter(MediaAsset.id == UUID(asset_id)).first()
    if not asset or not asset.is_active:
        raise HTTPException(status_code=404, detail="Asset not found")

    _require_villa_access(claims, asset.villa_id)

    # Get specific version or current
    query = db.query(MediaVersion).filter(MediaVersion.asset_id == asset.id)
    if version:
        media_version = query.filter(MediaVersion.version_number == version).first()
    else:
        media_version = query.filter(MediaVersion.is_current == True).first()

    if not media_version:
        raise HTTPException(status_code=404, detail="Media version not found")

    url = generate_presigned_download_url(media_version.storage_key, expires_minutes)

    _log_access(db, asset, media_version, claims["user_id"], claims["role"], "DOWNLOAD", request)

    return {
        "download_url": url,
        "expires_in_minutes": expires_minutes,
        "version_number": media_version.version_number,
        "file_name": media_version.file_name,
        "file_size_bytes": media_version.file_size_bytes,
        "mime_type": media_version.mime_type,
    }


# ─────────────────────────────────────────────────────────────────────
# List / metadata endpoints
# ─────────────────────────────────────────────────────────────────────

@app.get("/media/villa/{villa_id}")
def list_villa_media(
    villa_id: str,
    request: Request,
    media_type: str = None,
    db: Session = Depends(get_db),
):
    """List all active media assets for a villa."""
    claims = _get_claims(request)
    _require_villa_access(claims, villa_id)

    query = db.query(MediaAsset).filter(
        MediaAsset.villa_id == villa_id,
        MediaAsset.is_active == True,
    )
    if media_type:
        query = query.filter(MediaAsset.media_type == MediaType(media_type.upper()))

    assets = query.all()

    result = []
    for a in assets:
        current_v = next((v for v in a.versions if v.is_current), None)
        result.append({
            "asset_id": str(a.id),
            "name": a.name,
            "media_type": a.media_type.value,
            "description": a.description,
            "version_count": len(a.versions),
            "current_version": current_v.version_number if current_v else None,
            "file_size_bytes": current_v.file_size_bytes if current_v else None,
            "created_at": a.created_at.isoformat(),
        })

    _publish_event("media.listed", {"villa_id": villa_id, "user_id": claims["user_id"]})
    return {"villa_id": villa_id, "assets": result, "total": len(result)}


@app.get("/media/{asset_id}/versions")
def list_versions(
    asset_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Full version history for an asset."""
    claims = _get_claims(request)

    asset = db.query(MediaAsset).filter(MediaAsset.id == UUID(asset_id)).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")

    _require_villa_access(claims, asset.villa_id)

    versions = (
        db.query(MediaVersion)
        .filter(MediaVersion.asset_id == asset.id)
        .order_by(MediaVersion.version_number)
        .all()
    )

    return {
        "asset_id": asset_id,
        "asset_name": asset.name,
        "versions": [
            {
                "version_id": str(v.id),
                "version_number": v.version_number,
                "file_name": v.file_name,
                "file_size_bytes": v.file_size_bytes,
                "mime_type": v.mime_type,
                "sha256": v.sha256_hash,
                "is_current": v.is_current,
                "uploaded_by": v.uploaded_by,
                "uploaded_at": v.uploaded_at.isoformat(),
            }
            for v in versions
        ],
    }


# ─────────────────────────────────────────────────────────────────────
# Access log endpoint (admin/agent only)
# ─────────────────────────────────────────────────────────────────────

@app.get("/media/access-logs")
def get_access_logs(
    request: Request,
    villa_id: str = None,
    user_id: str = None,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    claims = _get_claims(request)
    if claims["role"] not in ("SALES_AGENT", "ADMIN"):
        raise HTTPException(status_code=403, detail="Only agents and admins can view logs")

    query = db.query(AccessLog)
    if villa_id:
        query = query.filter(AccessLog.villa_id == villa_id)
    if user_id:
        query = query.filter(AccessLog.user_id == user_id)

    logs = query.order_by(AccessLog.timestamp.desc()).limit(limit).all()

    return {
        "logs": [
            {
                "log_id": str(log.id),
                "asset_id": str(log.asset_id),
                "user_id": log.user_id,
                "role": log.user_role,
                "villa_id": log.villa_id,
                "action": log.action,
                "ip_address": log.ip_address,
                "timestamp": log.timestamp.isoformat(),
            }
            for log in logs
        ],
        "total": len(logs),
    }


@app.get("/health")
def health():
    return {"status": "healthy", "service": "media-service"}