import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Boolean, DateTime, Enum, ForeignKey, Table
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database import Base


class UserRole(str, enum.Enum):
    CLIENT = "CLIENT"
    SALES_AGENT = "SALES_AGENT"
    ADMIN = "ADMIN"


# Many-to-many: clients are assigned to specific villas
client_villa_assignments = Table(
    "client_villa_assignments",
    Base.metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True),
    Column("villa_id", String(100), primary_key=True),
)


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(255), unique=True, nullable=False, index=True)
    full_name = Column(String(255), nullable=False)
    hashed_password = Column(String(255), nullable=False)
    role = Column(Enum(UserRole), nullable=False, default=UserRole.CLIENT)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # For CLIENT role: list of assigned villa IDs
    assigned_villas = relationship(
        "VillaAssignment",
        back_populates="user",
        cascade="all, delete-orphan",
    )


class VillaAssignment(Base):
    """Explicitly tracks which villas a CLIENT user can access."""
    __tablename__ = "villa_assignments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    villa_id = Column(String(100), nullable=False, index=True)
    assigned_at = Column(DateTime, default=datetime.utcnow)
    assigned_by = Column(UUID(as_uuid=True), nullable=True)  # admin who assigned

    user = relationship("User", back_populates="assigned_villas")
