from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr


class UserRegister(BaseModel):
    email: EmailStr
    full_name: str
    password: str
    role: str = "CLIENT"


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: str
    role: str


class TokenPayload(BaseModel):
    sub: str          # user_id
    email: str
    role: str
    assigned_villas: List[str] = []
    exp: int


class UserResponse(BaseModel):
    id: UUID
    email: str
    full_name: str
    role: str
    is_active: bool
    assigned_villas: List[str] = []
    created_at: datetime

    class Config:
        from_attributes = True


class AssignVillaRequest(BaseModel):
    user_id: UUID
    villa_id: str


class PermissionCheckRequest(BaseModel):
    user_id: str
    villa_id: str


class PermissionCheckResponse(BaseModel):
    allowed: bool
    reason: str
    role: str
