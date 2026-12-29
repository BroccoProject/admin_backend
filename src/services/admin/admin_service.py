from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import select

from infrastructure.auth.passwords import check_password, hash_password
from infrastructure.database.repositories.admin_repository import SQLAdminRepository
from infrastructure.database.models.admin_auth.admin_profile import AdminProfile
from infrastructure.database.models.admin_auth.access_request import AccessRequest
from infrastructure.auth.jwt_handler import create_confirmation_token, read_confirmation_token
from infrastructure.email.email_service import (
    build_approval_confirmation_email, build_approval_request_email, build_confirmation_email, can_send_email, panel_link, send_email,
)
from core.config import settings
from domain.auth.models import AdminUser
from domain.exceptions import InvalidInputError

SEND_AGAIN = timedelta(minutes=5)


class AdminService:
    def __init__(self, repository: SQLAdminRepository):
        self.repository = repository

    async def create_access_request(self, profile_id: UUID, message: str | None) -> AccessRequest:
        """Asks for the signed-in account. Its address was confirmed, so an administrator can trust the name in the request."""
        profile = await self.repository.get_profile(profile_id)
        if not profile or profile.role != "viewer":
            raise InvalidInputError("You already have access.")
        if not profile.email_confirmed:
            raise InvalidInputError("Confirm your email address first. The link is in the mail that we sent you.")
        req = await self.repository.create_access_request(profile, message)

        # The mail only tells that somebody waits. Approving needs an administrator who is signed in.
        subject, body = build_approval_request_email(req.email, message, panel_link("team"))
        await send_email(settings.ADMIN_EMAIL, subject, body)
        return req

    async def send_confirmation(self, profile_id: UUID) -> None:
        """Mails the link that proves that the address belongs to this account."""
        profile = await self.repository.get_profile(profile_id, lock=True)
        if not profile or profile.email_confirmed:
            raise InvalidInputError("Your email address is confirmed already.")
        if not can_send_email():
            raise InvalidInputError("This panel cannot send emails yet, so it cannot confirm your address. Tell an administrator, or sign in with Google or GitHub.")
        now = datetime.now(timezone.utc)
        if profile.confirmation_sent_at and now - profile.confirmation_sent_at < SEND_AGAIN:  # Otherwise a stranger's inbox could be flooded.
            raise InvalidInputError("We sent you a mail a moment ago. Look into your spam folder too, or try again in a few minutes.")
        profile.confirmation_sent_at = now
        await self.repository.db.commit()
        token = create_confirmation_token(profile.id, profile.email)
        subject, body = build_confirmation_email(panel_link(f"auth/confirm?token={token}"))
        await send_email(profile.email, subject, body)

    async def confirm_email(self, profile_id: UUID, token: str) -> None:
        """The link only works for the account that asked for it. Otherwise a colleague who clicks it would confirm the account of a stranger."""
        profile = await self.repository.get_profile(profile_id, lock=True)
        if not profile or read_confirmation_token(token) != (profile.id, profile.email):
            raise InvalidInputError("This link does not work for the account that you are signed in with, or it is too old. Ask for a new one.")
        profile.email_confirmed_at = profile.email_confirmed_at or datetime.now(timezone.utc)
        await self.repository.db.commit()

    async def access_status(self, user: AdminUser) -> str:
        if not user.email_confirmed:
            return "confirm_email"
        request = await self.repository.get_latest_access_request(user.id)
        return {"pending": "waiting_approval", "rejected": "access_rejected"}.get(request.status if request else "", "not_registered")

    async def approve_access_request(self, request_id: UUID, resolved_by: UUID) -> AccessRequest:
        req = await self.repository.get_access_request_by_id(request_id, lock=True)
        if not req:
            raise HTTPException(status_code=404, detail="Request not found")
        await self.repository.approve_access_request(req, resolved_by)

        subject, body = build_approval_confirmation_email(req.email)
        await send_email(req.email, subject, body)
        return req

    async def reject_access_request(self, request_id: UUID, resolved_by: UUID) -> AccessRequest:
        req = await self.repository.get_access_request_by_id(request_id)
        if not req:
            raise HTTPException(status_code=404, detail="Request not found")
            
        await self.repository.reject_access_request(req, resolved_by=resolved_by)
        return req

    async def get_access_requests(self, status: str | None = None) -> list[AccessRequest]:
        return await self.repository.get_access_requests(status=status)

    async def get_team_members(self) -> list[AdminProfile]:
        return await self.repository.get_team_members()

    async def update_team_member_role(self, member_id: UUID, role: str, current_admin_id: UUID) -> AdminProfile:
        if member_id == current_admin_id:
            raise HTTPException(status_code=400, detail="You cannot change your own role to avoid lockout")
            
        member = await self.repository.get_profile(member_id)
        if member and role != "viewer" and not member.email_confirmed:
            raise InvalidInputError(f"Nobody knows yet if {member.email} belongs to this account, because the address is not confirmed.")
        profile = await self.repository.update_team_member_role(member_id, role)
        if not profile:
            raise HTTPException(status_code=404, detail="Team member not found")
            
        return profile

    async def delete_team_member(self, member_id: UUID, current_admin_id: UUID) -> None:
        if member_id == current_admin_id:
            raise HTTPException(status_code=400, detail="You cannot revoke your own access")
            
        success = await self.repository.delete_team_member(member_id)
        if not success:
            raise HTTPException(status_code=404, detail="Team member not found")

    async def register_local(self, email: str, password: str) -> str:
        """Returns what the person has to do next."""
        existing = await self.repository.get_by_email(email)
        if existing:
            raise HTTPException(status_code=409, detail="Email already registered")
            
        hashed_password = hash_password(password)
        profile = await self.repository.create_profile(
            email=email,
            role='viewer',
            auth_provider='local',
            provider_id=None,
            password_hash=hashed_password
        )
        if can_send_email():
            await self.send_confirmation(profile.id)
            return "Your account is ready. Sign in and confirm your email address with the link that we sent you."
        return "Your account is ready, but this panel cannot send emails yet. Ask an administrator for help, or sign in with Google or GitHub."

    async def login_local(self, email: str, password: str) -> AdminProfile:
        result = await self.repository.db.execute(select(AdminProfile).where(AdminProfile.email == email))
        profile = result.scalar_one_or_none()
        
        if not profile:
            raise HTTPException(status_code=401, detail="Invalid email or password")
            
        if profile.auth_provider != 'local' or not profile.password_hash:
            raise HTTPException(status_code=401, detail="Invalid email or password")
            
        if not check_password(password, profile.password_hash):
            raise HTTPException(status_code=401, detail="Invalid email or password")
            
        return profile

    async def get_or_create_oauth_profile(self, provider: str, provider_id: str, email: str) -> AdminProfile:
        """Only for an address that the provider has confirmed."""
        result = await self.repository.db.execute(
            select(AdminProfile).where(
                AdminProfile.auth_provider == provider,
                AdminProfile.provider_id == provider_id
            )
        )
        profile = result.scalar_one_or_none()
        if profile:
            return profile
            
        new_profile = AdminProfile(
            email=email,
            role="viewer",
            auth_provider=provider,
            provider_id=provider_id,
            password_hash=None,
            email_confirmed_at=datetime.now(timezone.utc)
        )
        self.repository.db.add(new_profile)
        await self.repository.db.commit()
        await self.repository.db.refresh(new_profile)
        return new_profile
