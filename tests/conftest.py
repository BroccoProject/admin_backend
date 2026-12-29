import os
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

if os.getenv("BROCCO_ENV") != "local" or "_test" not in os.getenv("DATABASE_URL", ""):
    pytest.exit("Run the tests with: uv run scripts/dev.py test", returncode=2)

from sqlalchemy import text  # noqa: E402

from api.dependencies.auth import get_current_admin_user  # noqa: E402
from domain.auth.models import AdminUser, UserRole  # noqa: E402
from infrastructure.database.connection import AsyncSessionLocal, Base, engine  # noqa: E402
from infrastructure.database.connection_admin import AdminBase, AsyncAdminSessionLocal, engine_admin  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
async def one_event_loop(anyio_backend):
    """Database connections belong to an event loop, so all tests share one."""
    yield
    await engine.dispose()
    await engine_admin.dispose()


@pytest.fixture
async def clean_databases(one_event_loop):
    for db_engine, base in ((engine, Base), (engine_admin, AdminBase)):
        tables = ", ".join(f'"{t.name}"' for t in base.metadata.sorted_tables)
        async with db_engine.begin() as connection:
            await connection.execute(text(f"TRUNCATE {tables} CASCADE"))
    yield


@pytest.fixture
async def db(clean_databases):
    async with AsyncSessionLocal() as session:
        yield session


@pytest.fixture
async def admin_db(clean_databases):
    async with AsyncAdminSessionLocal() as session:
        yield session


@pytest.fixture
async def api(clean_databases):
    app.dependency_overrides[get_current_admin_user] = lambda: AdminUser(
        id=uuid4(), email="test@example.com", role=UserRole.ADMIN, auth_provider="local"
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1") as client:
        yield client
    app.dependency_overrides.clear()
