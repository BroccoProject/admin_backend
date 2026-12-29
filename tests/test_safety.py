import pytest

from core.db_guard import FLAG, require_local
from infrastructure.auth.passwords import check_password, hash_password


def test_migrations_refuse_a_remote_database(monkeypatch):
    require_local("postgresql+asyncpg://a@127.0.0.1:5434/brocco")
    remote = "postgresql+asyncpg://a:b@db.example.supabase.co:5432/postgres"
    with pytest.raises(SystemExit, match="Refusing"):
        require_local(remote)
    monkeypatch.setenv(FLAG, "yes")
    require_local(remote)


def test_passwords():
    stored = hash_password("ż" * 60)  # more than 72 bytes
    assert check_password("ż" * 60, stored) and not check_password("wrong", stored)


async def test_password_login(api):
    account = {"email": "someone@example.com", "password": "secret-password"}
    assert (await api.post("/auth/register", json=account)).status_code == 200
    assert (await api.post("/auth/login", json=account)).status_code == 200
    assert (await api.post("/auth/login", json={**account, "password": "no"})).status_code == 401
