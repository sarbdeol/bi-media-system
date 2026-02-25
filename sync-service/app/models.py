import enum
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, Enum, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://biprops:biprops_secret@postgres/sync_db"
    REDIS_URL: str = "redis://redis:6379/0"
    AUTH_SERVICE_URL: str = "http://auth-service:8000"
    MEDIA_SERVICE_URL: str = "http://media-service:8000"

    class Config:
        env_file = ".env"


settings = Settings()

# Lazy engine — does NOT connect at import time
engine = create_engine(settings.DATABASE_URL, pool_size=10, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class SyncStatus(str, enum.Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class SyncJob(Base):
    __tablename__ = "sync_jobs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String(100), nullable=False, index=True)
    villa_id = Column(String(100), nullable=False, index=True)
    trigger_type = Column(String(50), default="WIFI")
    status = Column(Enum(SyncStatus), default=SyncStatus.PENDING)
    assets_total = Column(Integer, default=0)
    assets_synced = Column(Integer, default=0)
    assets_skipped = Column(Integer, default=0)
    error_message = Column(String(500), nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)