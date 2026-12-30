"""Payloads of the JSON API (`/auth`)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    #: The authenticator code, for a person who needs the second step.
    code: str | None = Field(default=None, max_length=16)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class SessionView(BaseModel):
    """One of the person's own sessions. No token and no hash."""

    id: UUID
    current: bool
    created_at: datetime
    last_seen_at: datetime | None
    ip: str | None
    user_agent: str | None


class CurrentUserResponse(BaseModel):
    id: UUID
    email: EmailStr
    first_name: str
    last_name: str
    tenant_id: UUID


class PushAddressRequest(BaseModel):
    """What the device was given to take push messages at."""

    address: str = Field(min_length=1, max_length=2000)
