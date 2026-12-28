from pydantic import BaseModel, Field
from uuid import UUID
from datetime import datetime

from domain.auth.models import UserRole

class AccessRequestCreate(BaseModel):
    """Who asks is known from the session, so there is no address in it."""
    message: str | None = Field(None, max_length=1000)

class AccessRequestResponse(BaseModel):
    id: UUID
    email: str
    message: str | None
    status: str
    created_at: datetime
    resolved_at: datetime | None

    model_config = {"from_attributes": True}

class AccessRequestListResponse(BaseModel):
    items: list[AccessRequestResponse]
    total: int

class TeamMemberResponse(BaseModel):
    id: UUID
    email: str
    role: str
    email_confirmed: bool
    created_at: datetime

    model_config = {"from_attributes": True}

class TeamMemberListResponse(BaseModel):
    items: list[TeamMemberResponse]
    total: int

class UpdateRoleRequest(BaseModel):
    role: UserRole
