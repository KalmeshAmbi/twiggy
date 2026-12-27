import os

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings


@pytest.fixture
def base_url() -> str:
    value = os.getenv("TWIGGY_TEST_URL")
    if not value:
        pytest.skip("Set TWIGGY_TEST_URL to a running server with an isolated test database")
    return value.rstrip("/")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def test_db():
    config = settings()
    url = make_url(config.database_url)
    if not url.database or not url.database.endswith("_test"):
        pytest.fail("Integration fixtures require a separate database whose name ends in _test")
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        previous = await connection.scalar(
            text("SELECT open_hours FROM restaurants WHERE id='R001'")
        )
        if previous is None:
            pytest.fail("Seed the isolated test database before running integration checks")
        await connection.execute(
            text("UPDATE restaurants SET open_hours='00:00-00:00' WHERE id='R001'")
        )
    try:
        yield engine
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE restaurants SET open_hours=:hours WHERE id='R001'"),
                {"hours": previous},
            )
        await engine.dispose()


@pytest_asyncio.fixture
async def client(base_url):
    async with httpx.AsyncClient(base_url=base_url, timeout=25, trust_env=False) as connection:
        yield connection


@pytest_asyncio.fixture
async def account(client, base_url, test_db):
    response = await client.post(
        "/api/eval/token",
        json={
            "diet": "veg",
            "allergens": ["peanuts"],
            "city": "Bengaluru",
            "budget": 500,
        },
    )
    assert response.status_code == 200, response.text
    assert list(response.json()) == ["token"]
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    return client


@pytest_asyncio.fixture
async def db_engine(base_url, test_db):
    # Per-test pool for direct fixture mutations from function-scoped loops.
    engine = create_async_engine(settings().database_url)
    try:
        yield engine
    finally:
        await engine.dispose()
