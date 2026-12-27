import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request, Response
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.db import Session
from app.db.models import Credential, EvalWindow, User
from app.policies import DomainError, Profile, now

COOKIE = "twiggy_session"
CSRF_COOKIE = "twiggy_csrf"
HASHER = PasswordHasher()
DUMMY = HASHER.hash(secrets.token_urlsafe(24))


@dataclass(frozen=True)
class Principal:
    id: str
    digest: str
    scope: str
    csrf: str | None


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(
    session: AsyncSession, user: User, scope: str, lifetime: timedelta
) -> tuple[str, str | None]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32) if scope == "browser" else None
    session.add(
        Credential(
            digest=digest(token),
            user_id=user.id,
            scope=scope,
            csrf=csrf,
            expires=now() + lifetime,
        )
    )
    return token, csrf


def create_user(profile: Profile, email: str | None = None, password: str | None = None) -> User:
    return User(
        id=str(uuid4()), email=email, password=password, profile=profile.model_dump(mode="json")
    )


async def signup(email: str, password: str, profile: Profile) -> tuple[str, str | None]:
    hashed = await run_in_threadpool(HASHER.hash, password)
    async with Session.begin() as session:
        user = create_user(profile, email, hashed)
        session.add(user)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise DomainError("EMAIL_EXISTS", "This email is already registered.", 409) from exc
        return await issue(session, user, "browser", timedelta(days=7))


async def login(email: str, password: str) -> tuple[str, str | None]:
    async with Session.begin() as session:
        user = await session.scalar(select(User).where(User.email == email))
        try:
            await run_in_threadpool(
                HASHER.verify, (user.password if user else None) or DUMMY, password
            )
        except (VerificationError, InvalidHashError) as exc:
            raise DomainError("INVALID_LOGIN", "Email or password is incorrect.", 401) from exc
        if user is None or user.password is None:
            raise DomainError("INVALID_LOGIN", "Email or password is incorrect.", 401)
        if HASHER.check_needs_rehash(user.password):
            user.password = await run_in_threadpool(HASHER.hash, password)
        return await issue(session, user, "browser", timedelta(days=7))


def browser_cookies(response: Response, token: str, csrf: str | None) -> None:
    secure = settings().secure_cookies
    response.set_cookie(COOKIE, token, httponly=True, secure=secure, samesite="lax", max_age=604800)
    if csrf:
        response.set_cookie(CSRF_COOKIE, csrf, secure=secure, samesite="lax", max_age=604800)


async def authenticate(raw: str, scopes: set[str]) -> Principal:
    if not raw or len(raw) > 128:
        raise DomainError("UNAUTHORIZED", "Sign in or supply a valid bearer credential.", 401)
    async with Session() as session:
        cred = await session.get(Credential, digest(raw))
        if cred is None or cred.scope not in scopes or cred.expires <= now():
            raise DomainError("UNAUTHORIZED", "Credential is invalid or expired.", 401)
        return Principal(cred.user_id, cred.digest, cred.scope, cred.csrf)


def bearer(header: str) -> str:
    scheme, _, value = header.partition(" ")
    return value if scheme.casefold() == "bearer" else ""


def validate_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin not in settings().allowed_origins:
        raise DomainError("ORIGIN_DENIED", "Origin is not allowed.", 403)


async def request_user(request: Request) -> Principal:
    header = request.headers.get("authorization")
    if header is not None:
        return await authenticate(bearer(header), {"commerce"})
    principal = await authenticate(request.cookies.get(COOKIE, ""), {"browser"})
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        validate_origin(request)
        csrf = request.headers.get("x-csrf-token", "")
        if not principal.csrf or not hmac.compare_digest(principal.csrf, csrf):
            raise DomainError("CSRF", "The CSRF token is missing or invalid.", 403)
    return principal


async def revoke(principal: Principal, all_commerce: bool = False) -> None:
    async with Session.begin() as session:
        query = delete(Credential)
        if all_commerce:
            query = query.where(Credential.user_id == principal.id, Credential.scope == "commerce")
        else:
            query = query.where(Credential.digest == principal.digest)
        await session.execute(query)


async def quota(session: AsyncSession, action: str, ip: str, limit: int) -> None:
    window = int(now().timestamp() // 60)
    key = f"{action}:{window}:{digest(ip)[:32]}"
    statement = insert(EvalWindow).values(key=key, hits=1)
    count = await session.scalar(
        statement.on_conflict_do_update(
            index_elements=[EvalWindow.key],
            set_={"hits": EvalWindow.hits + 1},
            where=EvalWindow.hits < limit,
        ).returning(EvalWindow.hits)
    )
    if count is None:
        raise DomainError("RATE_LIMIT", "Please retry in a minute.", 429)
