from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.models import User, UserRole, VillaAssignment
from app.schemas import UserRegister
from app.auth import hash_password


def get_user_by_email(db: Session, email: str) -> Optional[User]:
    return db.query(User).filter(User.email == email).first()


def get_user_by_id(db: Session, user_id: UUID) -> Optional[User]:
    return db.query(User).filter(User.id == user_id).first()


def create_user(db: Session, data: UserRegister) -> User:
    user = User(
        email=data.email,
        full_name=data.full_name,
        hashed_password=hash_password(data.password),
        role=UserRole(data.role.upper()),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_user_villa_ids(db: Session, user_id: UUID) -> list[str]:
    assignments = (
        db.query(VillaAssignment)
        .filter(VillaAssignment.user_id == user_id)
        .all()
    )
    return [a.villa_id for a in assignments]


def assign_villa_to_user(
    db: Session, user_id: UUID, villa_id: str, assigned_by: Optional[UUID] = None
) -> VillaAssignment:
    # Prevent duplicates
    existing = (
        db.query(VillaAssignment)
        .filter(
            VillaAssignment.user_id == user_id,
            VillaAssignment.villa_id == villa_id,
        )
        .first()
    )
    if existing:
        return existing

    assignment = VillaAssignment(
        user_id=user_id,
        villa_id=villa_id,
        assigned_by=assigned_by,
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return assignment


def check_villa_permission(db: Session, user_id: UUID, villa_id: str) -> tuple[bool, str]:
    """Returns (allowed, reason)."""
    user = get_user_by_id(db, user_id)
    if not user:
        return False, "User not found"
    if not user.is_active:
        return False, "User account is inactive"

    # SALES_AGENT and ADMIN can access all villas
    if user.role in (UserRole.SALES_AGENT, UserRole.ADMIN):
        return True, f"Allowed: {user.role.value} has unrestricted access"

    # CLIENT: only assigned villas
    villa_ids = get_user_villa_ids(db, user_id)
    if villa_id in villa_ids:
        return True, "Allowed: villa is assigned to this client"

    return False, "Denied: villa not assigned to this client"
