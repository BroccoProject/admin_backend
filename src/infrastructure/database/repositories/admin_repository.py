from uuid import UUID
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.database.models.admin_auth.admin_profile import AdminProfile
from infrastructure.database.models.admin_auth.access_request import AccessRequest
from domain.auth.models import AdminUser, UserRole

class SQLAdminRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, admin_id: UUID) -> AdminUser | None:
        result = await self.db.execute(
            select(AdminProfile).where(AdminProfile.id == admin_id)
        )
        profile = result.scalar_one_or_none()
        
        if not profile:
            return None
            
        return AdminUser(
            id=profile.id,
            email=profile.email,
            role=UserRole(profile.role),
            auth_provider=profile.auth_provider,
            provider_id=profile.provider_id,
            email_confirmed=profile.email_confirmed
        )

    async def get_by_provider(self, provider: str, provider_id: str) -> AdminUser | None:
        result = await self.db.execute(
            select(AdminProfile).where(
                AdminProfile.auth_provider == provider,
                AdminProfile.provider_id == provider_id
            )
        )
        profile = result.scalar_one_or_none()
        
        if not profile:
            return None
            
        return AdminUser(
            id=profile.id,
            email=profile.email,
            role=UserRole(profile.role),
            auth_provider=profile.auth_provider,
            provider_id=profile.provider_id,
            email_confirmed=profile.email_confirmed
        )

    async def get_by_email(self, email: str) -> AdminUser | None:
        result = await self.db.execute(
            select(AdminProfile).where(AdminProfile.email == email).order_by(AdminProfile.created_at.desc()).limit(1)
        )
        profile = result.scalar_one_or_none()
        
        if not profile:
            return None
            
        return AdminUser(
            id=profile.id,
            email=profile.email,
            role=UserRole(profile.role),
            auth_provider=profile.auth_provider,
            provider_id=profile.provider_id,
            email_confirmed=profile.email_confirmed
        )

    async def create_profile(
        self,
        email: str,
        role: str,
        auth_provider: str,
        provider_id: str | None,
        password_hash: str | None = None,
        created_by: UUID | None = None
    ) -> AdminUser:
        new_profile = AdminProfile(
            email=email,
            role=role,
            auth_provider=auth_provider,
            provider_id=provider_id,
            password_hash=password_hash,
            created_by=created_by
        )
        self.db.add(new_profile)
        await self.db.commit()
        await self.db.refresh(new_profile)
        return AdminUser(
            id=new_profile.id,
            email=new_profile.email,
            role=UserRole(new_profile.role),
            auth_provider=new_profile.auth_provider,
            provider_id=new_profile.provider_id
        )

    async def get_profile(self, profile_id: UUID, lock: bool = False) -> AdminProfile | None:
        return await self.db.get(AdminProfile, profile_id, populate_existing=lock, with_for_update=lock or None)

    async def create_access_request(self, profile: AdminProfile, message: str | None) -> AccessRequest:
        req = AccessRequest(email=profile.email, message=message, profile_id=profile.id)
        self.db.add(req)
        try:
            await self.db.commit()
        except IntegrityError:  # An account has one open request, also when somebody clicks twice.
            await self.db.rollback()
            raise HTTPException(status_code=409, detail="You already asked for access. An administrator has to approve it.") from None
        await self.db.refresh(req)
        return req

    async def get_latest_access_request(self, profile_id: UUID) -> AccessRequest | None:
        result = await self.db.execute(
            select(AccessRequest).where(AccessRequest.profile_id == profile_id).order_by(AccessRequest.created_at.desc()).limit(1)
        )
        return result.scalar_one_or_none()

    async def get_access_requests(self, status: str | None = None):
        query = select(AccessRequest).order_by(AccessRequest.created_at.desc())
        if status:
            query = query.where(AccessRequest.status == status)
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def get_access_request_by_id(self, request_id: UUID, lock: bool = False) -> AccessRequest | None:
        return await self.db.get(AccessRequest, request_id, populate_existing=lock, with_for_update=lock or None)

    async def approve_access_request(self, request: AccessRequest, resolved_by: UUID) -> AdminProfile:
        if request.status != "pending":
            raise HTTPException(status_code=400, detail="Somebody already decided about this request.")
        # An old request without an account proves nothing about who asked.
        profile = await self.get_profile(request.profile_id, lock=True) if request.profile_id else None
        if not profile:
            raise HTTPException(status_code=404, detail="The account of this request does not exist any more.")
        if profile.role == "viewer":  # Somebody may have made this person an admin meanwhile.
            profile.role = "editor"
        request.status, request.resolved_at, request.resolved_by = "approved", datetime.now(timezone.utc), resolved_by
        await self.db.commit()
        return profile

    async def reject_access_request(self, request, resolved_by: UUID) -> None:
        if request.status != "pending":
            raise HTTPException(status_code=400, detail="Request is not pending.")
            
        request.status = "rejected"
        request.resolved_at = datetime.now(timezone.utc)
        request.resolved_by = resolved_by
        
        await self.db.commit()

    async def get_team_members(self) -> list[AdminProfile]:
        result = await self.db.execute(
            select(AdminProfile).order_by(AdminProfile.email)
        )
        return list(result.scalars().all())

    async def update_team_member_role(self, member_id: UUID, role: str) -> AdminProfile | None:
        result = await self.db.execute(
            select(AdminProfile).where(AdminProfile.id == member_id)
        )
        profile = result.scalar_one_or_none()
        if not profile:
            return None
        
        profile.role = role
        await self.db.commit()
        await self.db.refresh(profile)
        return profile

    async def delete_team_member(self, member_id: UUID) -> bool:
        result = await self.db.execute(
            select(AdminProfile).where(AdminProfile.id == member_id)
        )
        profile = result.scalar_one_or_none()
        if not profile:
            return False
            
        await self.db.delete(profile)
        await self.db.commit()
        return True
