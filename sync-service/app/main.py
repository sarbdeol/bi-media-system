"""
Sync Service
============
WiFi-triggered media synchronisation with delta computation.
"""

import json
import time
from datetime import datetime
from uuid import UUID

import httpx
import redis as _redis
from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import Base, SessionLocal, SyncJob, SyncStatus, engine, settings

app = FastAPI(title="Sync Service", version="1.0.0")
redis_client = _redis.from_url(settings.REDIS_URL, decode_responses=True)


def _create_tables_with_retry(retries: int = 10, delay: float = 3.0):
    for attempt in range(retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            Base.metadata.create_all(bind=engine)
            print("Sync DB tables ready.")
            return
        except Exception as e:
            print(f"Sync DB not ready (attempt {attempt+1}/{retries}): {e}")
            time.sleep(delay)
    raise RuntimeError("Could not connect to sync_db after retries.")


@app.on_event("startup")
def startup():
    _create_tables_with_retry()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _verify_token(token: str) -> dict:
    try:
        resp = httpx.post(
            f"{settings.AUTH_SERVICE_URL}/auth/verify-token",
            json={"token": token},
            timeout=5,
        )
        data = resp.json()
        if not data.get("valid"):
            raise HTTPException(status_code=401, detail="Invalid token")
        return data
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Auth service unavailable")


def _get_claims(request: Request) -> dict:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return _verify_token(header.split(" ", 1)[1])


class SyncTriggerRequest(BaseModel):
    villa_id: str
    trigger_type: str = "WIFI"
    local_manifest: dict = {}


@app.post("/sync/trigger", status_code=202)
def trigger_sync(body: SyncTriggerRequest, request: Request, db: Session = Depends(get_db)):
    claims = _get_claims(request)

    try:
        perm_resp = httpx.post(
            f"{settings.AUTH_SERVICE_URL}/auth/check-permission",
            json={"user_id": claims["user_id"], "villa_id": body.villa_id},
            timeout=5,
        )
        perm = perm_resp.json()
        if not perm.get("allowed"):
            raise HTTPException(status_code=403, detail=perm.get("reason"))
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Auth service unavailable")

    job = SyncJob(
        user_id=claims["user_id"],
        villa_id=body.villa_id,
        trigger_type=body.trigger_type,
        status=SyncStatus.IN_PROGRESS,
        started_at=datetime.utcnow(),
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    try:
        auth_header = request.headers.get("Authorization")
        media_resp = httpx.get(
            f"{settings.MEDIA_SERVICE_URL}/media/villa/{body.villa_id}",
            headers={"Authorization": auth_header},
            timeout=10,
        )
        server_assets = media_resp.json().get("assets", [])
    except httpx.RequestError:
        job.status = SyncStatus.FAILED
        job.error_message = "Could not reach Media Service"
        db.commit()
        raise HTTPException(status_code=503, detail="Media service unavailable")

    to_download = []
    skipped = []

    for asset in server_assets:
        asset_id = asset["asset_id"]
        server_version = asset["current_version"]
        local = body.local_manifest.get(asset_id, {})
        if local.get("version") == server_version:
            skipped.append(asset_id)
        else:
            to_download.append({
                "asset_id": asset_id,
                "name": asset["name"],
                "media_type": asset["media_type"],
                "current_version": server_version,
                "file_size_bytes": asset.get("file_size_bytes"),
            })

    job.status = SyncStatus.COMPLETED
    job.assets_total = len(server_assets)
    job.assets_synced = len(to_download)
    job.assets_skipped = len(skipped)
    job.completed_at = datetime.utcnow()
    db.commit()

    redis_client.publish("sync_events", json.dumps({
        "type": "sync.completed",
        "job_id": str(job.id),
        "user_id": claims["user_id"],
        "villa_id": body.villa_id,
        "assets_synced": len(to_download),
        "assets_skipped": len(skipped),
    }))

    return {
        "job_id": str(job.id),
        "status": "COMPLETED",
        "villa_id": body.villa_id,
        "trigger_type": body.trigger_type,
        "to_download": to_download,
        "already_up_to_date": skipped,
        "summary": {
            "total_assets": len(server_assets),
            "need_download": len(to_download),
            "up_to_date": len(skipped),
        },
    }


@app.get("/sync/jobs/{user_id}")
def get_sync_jobs(user_id: str, request: Request, limit: int = 20, db: Session = Depends(get_db)):
    claims = _get_claims(request)
    if claims["role"] not in ("SALES_AGENT", "ADMIN") and claims["user_id"] != user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    jobs = (
        db.query(SyncJob)
        .filter(SyncJob.user_id == user_id)
        .order_by(SyncJob.created_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "jobs": [
            {
                "job_id": str(j.id),
                "villa_id": j.villa_id,
                "trigger_type": j.trigger_type,
                "status": j.status.value,
                "assets_total": j.assets_total,
                "assets_synced": j.assets_synced,
                "assets_skipped": j.assets_skipped,
                "started_at": j.started_at.isoformat() if j.started_at else None,
                "completed_at": j.completed_at.isoformat() if j.completed_at else None,
            }
            for j in jobs
        ]
    }


@app.get("/health")
def health():
    return {"status": "healthy", "service": "sync-service"}