"""
Notification Service
====================
Subscribes to Redis pub/sub channels published by Media and Sync services.
"""

import json
import time
import threading
import uuid
from datetime import datetime

import redis as _redis
from fastapi import FastAPI, HTTPException
from pydantic_settings import BaseSettings
from sqlalchemy import Column, DateTime, String, Text, Boolean, create_engine, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://biprops:biprops_secret@postgres/notification_db"
    REDIS_URL: str = "redis://redis:6379/0"

    class Config:
        env_file = ".env"


settings = Settings()

engine = create_engine(settings.DATABASE_URL, pool_size=5, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String(100), nullable=True, index=True)
    villa_id = Column(String(100), nullable=True, index=True)
    event_type = Column(String(100), nullable=False)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


def _create_tables_with_retry(retries: int = 10, delay: float = 3.0):
    for attempt in range(retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            Base.metadata.create_all(bind=engine)
            print("Notification DB tables ready.")
            return
        except Exception as e:
            print(f"DB not ready (attempt {attempt+1}/{retries}): {e}")
            time.sleep(delay)
    raise RuntimeError("Could not connect to notification_db after retries.")


app = FastAPI(title="Notification Service", version="1.0.0")


def _save_notification(user_id, villa_id, event_type, title, body):
    db = SessionLocal()
    try:
        n = Notification(user_id=user_id, villa_id=villa_id, event_type=event_type, title=title, body=body)
        db.add(n)
        db.commit()
    except Exception as e:
        print(f"[notification] DB write error: {e}")
        db.rollback()
    finally:
        db.close()


def _handle_media_event(event: dict):
    if event.get("type") == "media.uploaded":
        _save_notification(
            user_id=None, villa_id=event.get("villa_id"), event_type="media.uploaded",
            title="New Media Uploaded",
            body=f"New file uploaded to villa {event.get('villa_id')} (v{event.get('version_number')}) by {event.get('uploaded_by')}.",
        )


def _handle_sync_event(event: dict):
    if event.get("type") == "sync.completed":
        _save_notification(
            user_id=event.get("user_id"), villa_id=event.get("villa_id"), event_type="sync.completed",
            title="Sync Completed",
            body=f"Villa {event.get('villa_id')}: {event.get('assets_synced')} new files, {event.get('assets_skipped')} up to date.",
        )


def _redis_subscriber():
    while True:
        try:
            r = _redis.from_url(settings.REDIS_URL, decode_responses=True)
            pubsub = r.pubsub()
            pubsub.subscribe("media_events", "sync_events")
            print("Notification subscriber connected.")
            for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    event = json.loads(message["data"])
                    if message["channel"] == "media_events":
                        _handle_media_event(event)
                    elif message["channel"] == "sync_events":
                        _handle_sync_event(event)
                except Exception as e:
                    print(f"[notification] Event error: {e}")
        except Exception as e:
            print(f"[notification] Redis error: {e}. Retrying in 5s...")
            time.sleep(5)


@app.on_event("startup")
def startup():
    _create_tables_with_retry()
    t = threading.Thread(target=_redis_subscriber, daemon=True)
    t.start()


@app.get("/notifications/{user_id}")
def get_notifications(user_id: str, unread_only: bool = False, limit: int = 50):
    db = SessionLocal()
    try:
        query = db.query(Notification).filter(
            (Notification.user_id == user_id) | (Notification.user_id == None)
        )
        if unread_only:
            query = query.filter(Notification.is_read == False)
        rows = query.order_by(Notification.created_at.desc()).limit(limit).all()
        return {
            "notifications": [
                {"id": str(n.id), "event_type": n.event_type, "villa_id": n.villa_id,
                 "title": n.title, "body": n.body, "is_read": n.is_read,
                 "created_at": n.created_at.isoformat()}
                for n in rows
            ],
            "total": len(rows),
        }
    finally:
        db.close()


@app.patch("/notifications/{notification_id}/read")
def mark_as_read(notification_id: str):
    db = SessionLocal()
    try:
        n = db.query(Notification).filter(Notification.id == uuid.UUID(notification_id)).first()
        if not n:
            raise HTTPException(status_code=404, detail="Notification not found")
        n.is_read = True
        db.commit()
        return {"message": "Marked as read"}
    finally:
        db.close()


@app.get("/health")
def health():
    return {"status": "healthy", "service": "notification-service"}