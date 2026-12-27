from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Route

from app import agent, auth
from app.api import Chat, Identity, router, sse, stream
from app.config import ROOT
from app.db import engine
from app.mcp_server import AuthenticatedMCP, mcp
from app.policies import CITIES, DomainError


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        await engine.dispose()


app = FastAPI(
    title="Twiggy Commerce API", version="0.1.0", lifespan=lifespan, redirect_slashes=False
)
app.router.routes.append(Route("/mcp", AuthenticatedMCP()))
app.include_router(router)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "app" / "templates")


@app.exception_handler(DomainError)
async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse({"code": exc.code, "message": str(exc)}, status_code=exc.status)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/ready")
async def readiness() -> JSONResponse:
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            config = Config(str(ROOT / "alembic.ini"))
            head = ScriptDirectory.from_config(config).get_current_head()
            restaurants = await connection.scalar(text("SELECT count(*) FROM restaurants"))
            dishes = await connection.scalar(text("SELECT count(*) FROM dishes"))
            if revision == head and restaurants == 120 and dishes == 3000:
                return JSONResponse(
                    {"status": "ready", "restaurants": restaurants, "dishes": dishes}
                )
    except SQLAlchemyError:
        pass
    return JSONResponse({"status": "waiting_for_migrations_or_catalogue"}, status_code=503)


@app.get("/api/chat/conversations")
async def conversations(identity: Identity) -> list[dict]:
    return await agent.conversations(identity.id)


@app.get("/api/chat/conversations/{conversation_id}")
async def transcript(conversation_id: str, identity: Identity) -> list[dict]:
    return await agent.transcript(identity.id, conversation_id)


@app.post("/api/chat")
async def chat(body: Chat, identity: Identity, request: Request):
    agent.valid_id(body.conversation_id)
    agent.valid_id(body.turn_id)
    message = body.message.strip()
    if not message:
        raise DomainError("EMPTY_MESSAGE", "Enter a message.")
    token = auth.bearer(request.headers.get("authorization", ""))

    async def generate() -> AsyncIterator[str]:
        try:
            async for name, data in agent.run_turn(
                identity, token, body.conversation_id, body.turn_id, message
            ):
                yield sse(name, data)
        except DomainError as exc:
            yield sse("error", {"code": exc.code, "message": str(exc)})
        yield sse("done", {})

    return stream(generate())


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home(request: Request):
    return templates.TemplateResponse(request, "index.html", {"cities": list(CITIES)})
