import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Integer, BigInteger, Boolean,
    DateTime, Enum, ForeignKey, Text, Index
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database import Base


class MediaType(str, enum.Enum):
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"
    DOCUMENT = "DOCUMENT"
    FLOOR_PLAN = "FLOOR_PLAN"
    VIRTUAL_TOUR = "VIRTUAL_TOUR"


class MediaAsset(Base):
    """
    Represents one logical media item (e.g., "Villa exterior photo").
    Multiple versions are stored in MediaVersion.
    """
    __tablename__ = "media_assets"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    villa_id = Column(String(100), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    media_type = Column(Enum(MediaType), nullable=False)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    created_by = Column(String(100), nullable=False)   # user_id
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    versions = relationship("MediaVersion", back_populates="asset", cascade="all, delete-orphan")
    access_logs = relationship("AccessLog", back_populates="asset")

    __table_args__ = (
        Index("ix_media_assets_villa_type", "villa_id", "media_type"),
    )


class MediaVersion(Base):
    """
    Each upload creates a new version. Duplicate files (same SHA-256) are
    rejected to avoid redundant storage.
    """
    __tablename__ = "media_versions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id = Column(UUID(as_uuid=True), ForeignKey("media_assets.id", ondelete="CASCADE"))
    version_number = Column(Integer, nullable=False)       # auto-incremented per asset
    file_name = Column(String(500), nullable=False)
    file_size_bytes = Column(BigInteger, nullable=False)
    mime_type = Column(String(100), nullable=False)
    sha256_hash = Column(String(64), nullable=False, unique=True, index=True)
    storage_key = Column(String(1000), nullable=False)     # MinIO object key
    is_current = Column(Boolean, default=True)             # only one version is "current"
    uploaded_by = Column(String(100), nullable=False)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

    asset = relationship("MediaAsset", back_populates="versions")

    __table_args__ = (
        Index("ix_media_versions_asset_version", "asset_id", "version_number"),
    )


class AccessLog(Base):
    """
    Immutable audit trail of every media access event.
    """
    __tablename__ = "access_logs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id = Column(UUID(as_uuid=True), ForeignKey("media_assets.id"))
    version_id = Column(UUID(as_uuid=True), ForeignKey("media_versions.id"), nullable=True)
    user_id = Column(String(100), nullable=False, index=True)
    user_role = Column(String(50), nullable=False)
    villa_id = Column(String(100), nullable=False)
    action = Column(String(50), nullable=False)    # UPLOAD, DOWNLOAD, VIEW, DELETE
    ip_address = Column(String(50), nullable=True)
    user_agent = Column(String(500), nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

    asset = relationship("MediaAsset", back_populates="access_logs")

    __table_args__ = (
        Index("ix_access_logs_user_time", "user_id", "timestamp"),
        Index("ix_access_logs_villa_time", "villa_id", "timestamp"),
    )
