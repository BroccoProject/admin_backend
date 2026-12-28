"""Who may use the panel. Only accounts with a confirmed address can ask, and only an administrator who is signed in can say yes."""
import re

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from infrastructure.auth.jwt_handler import create_confirmation_token, create_jwt
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import AccessRequest, AdminProfile
from infrastructure.database.repositories.admin_repository import SQLAdminRepository
from main import app
from services.admin import admin_service
from services.admin.admin_service import AdminService


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def send(to, subject, body):
        sent.append((to, subject, body))
    monkeypatch.setattr(admin_service, "send_email", send)
    return sent


@pytest.fixture
async def visitor(clean_databases):
    """Somebody with an own browser and real sessions. No other test has these."""
    clients = []

    def new() -> AsyncClient:
        clients.append(AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1"))
        return clients[-1]
    yield new
    for client in clients:
        await client.aclose()


async def sign_up(client: AsyncClient, email: str) -> AsyncClient:
    account = {"email": email, "password": "secret-password"}
    assert (await client.post("/auth/register", json=account)).status_code == 200
    assert (await client.post("/auth/login", json=account)).status_code == 200
    return client


async def profile(email: str) -> AdminProfile:
    async with AsyncAdminSessionLocal() as db:
        return (await db.execute(select(AdminProfile).where(AdminProfile.email == email))).scalar_one()


async def admin(client: AsyncClient) -> AsyncClient:
    async with AsyncAdminSessionLocal() as db:
        db.add(boss := AdminProfile(email="boss@example.com", auth_provider="google", provider_id="1", role="admin"))
        await db.commit()
    client.cookies.set("admin_session", create_jwt(boss.id, "admin"))
    return client


def link(mail: tuple) -> str:
    return re.search(r"http://localhost:4200/#/auth/confirm\?token=(\S+)", mail[2])[1]


async def test_from_signing_up_to_access(visitor, mails):
    ann, boss = await sign_up(visitor(), "ann@example.com"), await admin(visitor())
    assert (await ann.get("/auth/me")).json() == {"email": "ann@example.com", "role": "viewer", "access_status": "confirm_email"}
    refused = await ann.post("/access-requests", json={})
    assert refused.status_code == 422 and "Confirm your email address first" in refused.json()["detail"]
    assert mails[0][0] == "ann@example.com" and (await ann.post("/auth/confirm-email", json={"token": link(mails[0])})).status_code == 204
    assert (await ann.get("/auth/me")).json()["access_status"] == "not_registered"

    assert (await ann.post("/access-requests", json={"message": "Hi"})).json()["email"] == "ann@example.com"
    assert (await ann.post("/access-requests", json={})).status_code == 409 and (await ann.get("/recipes")).status_code == 403
    assert (await ann.get("/auth/me")).json()["access_status"] == "waiting_approval"
    assert "/#/team" in mails[-1][2] and "approve" not in mails[-1][2], "The mail has no link that gives access"
    waiting = (await boss.get("/access-requests?status=pending")).json()["items"]
    assert (await ann.post(f"/access-requests/{waiting[0]['id']}/approve")).status_code == 403, "Nobody approves themselves"
    assert (await boss.post(f"/access-requests/{waiting[0]['id']}/approve")).json()["status"] == "approved"
    assert (await ann.get("/recipes")).status_code == 200
    assert (await boss.post(f"/access-requests/{waiting[0]['id']}/approve")).status_code == 400
    assert (await ann.post("/access-requests", json={})).status_code == 422, "Who has access does not ask again"


async def test_nobody_can_ask_as_somebody_else(visitor, mails):
    stranger, boss = await sign_up(visitor(), "stranger@example.com"), await admin(visitor())
    await stranger.post("/auth/confirm-email", json={"token": link(mails[0])})
    asked = await stranger.post("/access-requests", json={"email": "colleague@example.com"})
    assert asked.json()["email"] == "stranger@example.com", "An address in the request does not count"
    # Signing up with the address of a colleague does not help either, also when the colleague opens the link.
    fake, colleague = await sign_up(visitor(), "colleague@example.com"), visitor()
    token = link(mails[-1])
    assert (await colleague.post("/auth/confirm-email", json={"token": token})).status_code == 401
    other = await sign_up(colleague, "other@example.com")
    assert (await other.post("/auth/confirm-email", json={"token": token})).status_code == 422
    assert (await fake.post("/access-requests", json={})).status_code == 422
    member = await profile("colleague@example.com")
    refused = await boss.patch(f"/access-requests/team/{member.id}/role", json={"role": "editor"})
    assert refused.status_code == 422 and "not confirmed" in refused.json()["detail"]
    assert not next(m for m in (await boss.get("/access-requests/team")).json()["items"] if m["email"] == "colleague@example.com")["email_confirmed"]


async def test_a_link_from_a_mail_is_no_session_and_a_session_no_link(visitor, mails):
    ann = await sign_up(visitor(), "ann@example.com")
    me, thief = await profile("ann@example.com"), visitor()
    thief.cookies.set("admin_session", create_confirmation_token(me.id, me.email))
    assert (await thief.get("/auth/me")).status_code == 401
    for token in (create_jwt(me.id, "viewer"), create_confirmation_token(me.id, "old@example.com"), "nonsense"):
        assert (await ann.post("/auth/confirm-email", json={"token": token})).status_code == 422
    assert (await ann.post("/auth/send-confirmation")).status_code == 422 and len(mails) == 1, "One mail in five minutes"


async def test_approving_never_takes_rights_away(visitor, mails):
    ann, boss = await sign_up(visitor(), "ann@example.com"), await admin(visitor())
    await ann.post("/auth/confirm-email", json={"token": link(mails[0])})
    request = (await ann.post("/access-requests", json={})).json()["id"]
    member = await profile("ann@example.com")
    assert (await boss.patch(f"/access-requests/team/{member.id}/role", json={"role": "admin"})).status_code == 200
    assert (await boss.patch(f"/access-requests/team/{member.id}/role", json={"role": "boss"})).status_code == 422
    assert (await boss.post(f"/access-requests/{request}/approve")).status_code == 200
    assert (await profile("ann@example.com")).role == "admin"


async def test_the_old_approval_link_is_gone(visitor, mails):
    ann = await sign_up(visitor(), "ann@example.com")
    await ann.post("/auth/confirm-email", json={"token": link(mails[0])})
    request = (await ann.post("/access-requests", json={})).json()["id"]
    assert (await visitor().get(f"/access-requests/{request}/approve")).status_code in (404, 405)
    assert (await visitor().post(f"/access-requests/{request}/approve")).status_code == 401
    async with AsyncAdminSessionLocal() as db:
        assert (await db.get(AccessRequest, request)).status == "pending"


async def test_google_and_github_confirm_the_address(clean_databases):
    async with AsyncAdminSessionLocal() as db:
        made = await AdminService(SQLAdminRepository(db)).get_or_create_oauth_profile("google", "g-1", "ann@example.com")
        assert made.email_confirmed and made.role == "viewer"
