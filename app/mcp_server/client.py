from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import settings


@asynccontextmanager
async def connect(token: str, url: str | None = None) -> AsyncIterator[ClientSession]:
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        async with streamable_http_client(
            url or settings().mcp_url, http_client=client, terminate_on_close=False
        ) as (read, write, _):
            async with ClientSession(
                read, write, read_timeout_seconds=timedelta(seconds=15)
            ) as session:
                await session.initialize()
                yield session
