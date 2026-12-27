import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, StringConstraints, field_validator
from sqlalchemy import select

from app import auth, commerce
from app.commerce.schemas import (
    Cart,
    Challenge,
    DeliveryAddress,
    Input,
    Item,
    Items,
    Payment,
    Placement,
    Preview,
    Search,
    SearchResult,
    Tracking,
)
from app.config import settings
from app.db import Session
from app.db.models import Credential, OrderEvent
from app.policies import DomainError, Profile, now

router = APIRouter(prefix="/api")
Identity = Annotated[auth.Principal, Depends(auth.request_user)]


class Account(Input):
    email: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            to_lower=True,
            pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$",
            max_length=254,
        ),
    ]
    password: str = Field(min_length=8, max_length=128)


class Signup(Account):
    profile: Profile = Field(default_factory=lambda: Profile.model_validate({}))


class TokenResult(Input):
    token: str


class Swap(Input):
    replacement: str = Field(alias="replacementDishId", max_length=12)


class Consent(Input):
    confirmation: str = Field(alias="confirmationId", min_length=1, max_length=64)
    challenge: str | None = Field(None, alias="challengeId", max_length=64)


class Reason(Input):
    reason: str | None = Field(None, max_length=200)


class Chat(Input):
    message: str = Field(min_length=1, max_length=2500)
    conversation_id: str = Field(alias="conversationId", max_length=36)
    turn_id: str = Field(alias="turnId", max_length=36)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def account_quota(request: Request, name: str) -> None:
    auth.validate_origin(request)
    async with Session.begin() as session:
        await auth.quota(session, name, client_ip(request), 20)


@router.post("/auth/signup", status_code=201)
async def signup(body: Signup, request: Request, response: Response) -> dict:
    await account_quota(request, "signup")
    token, csrf = await auth.signup(body.email, body.password, body.profile)
    auth.browser_cookies(response, token, csrf)
    return {"profile": body.profile.model_dump(mode="json")}


@router.post("/auth/login")
async def login(body: Account, request: Request, response: Response) -> dict:
    await account_quota(request, "login")
    token, csrf = await auth.login(body.email, body.password)
    auth.browser_cookies(response, token, csrf)
    return {"signedIn": True}


@router.post("/auth/logout")
async def logout(identity: Identity, response: Response) -> dict:
    await auth.revoke(identity)
    response.delete_cookie(auth.COOKIE)
    response.delete_cookie(auth.CSRF_COOKIE)
    return {"signedOut": True}


@router.post("/eval/token")
async def eval_token(body: Profile, request: Request, response: Response) -> TokenResult:
    if not settings().eval_enabled:
        raise DomainError("NOT_FOUND", "Evaluation token issuance is disabled.", 404)
    response.headers["Cache-Control"] = "no-store"
    async with Session.begin() as session:
        await auth.quota(session, "evaluation", client_ip(request), 120)
        user = auth.create_user(body)
        session.add(user)
        await session.flush()
        token, _ = await auth.issue(session, user, "commerce", timedelta(hours=2))
        return TokenResult(token=token)


@router.get("/profile")
async def profile(identity: Identity) -> Profile:
    async with Session() as session:
        user = await commerce.owner(session, identity.id)
        return Profile.model_validate(user.profile)


@router.put("/profile")
async def edit_profile(body: Profile, identity: Identity) -> Cart:
    return await commerce.update_profile(identity.id, body)


@router.put("/profile/address")
async def save_address(body: DeliveryAddress, identity: Identity) -> Cart:
    return await commerce.save_delivery(identity.id, body)


@router.delete("/cart/budget")
async def clear_budget(identity: Identity) -> Cart:
    return await commerce.clear_budget(identity.id)


@router.delete("/profile/memory")
async def clear_memory(identity: Identity) -> dict:
    async with Session.begin() as session:
        user = await commerce.owner(session, identity.id, lock=True)
        user.memory_since = now()
    return {"cleared": True}


@router.post("/profile/tokens")
async def create_token(identity: Identity, response: Response) -> TokenResult:
    if identity.scope != "browser":
        raise DomainError("SCOPE", "Sign in to manage MCP credentials.", 403)
    response.headers["Cache-Control"] = "no-store"
    async with Session.begin() as session:
        user = await commerce.owner(session, identity.id)
        token, _ = await auth.issue(session, user, "commerce", timedelta(days=7))
    return TokenResult(token=token)


@router.delete("/profile/tokens")
async def revoke_tokens(identity: Identity) -> dict:
    if identity.scope != "browser":
        raise DomainError("SCOPE", "Sign in to manage MCP credentials.", 403)
    await auth.revoke(identity, all_commerce=True)
    return {"revoked": True}


class SearchQuery(Search):
    @field_validator("exclude_allergens", mode="before")
    @classmethod
    def expand(cls, value: list[str]) -> list[str]:
        return [part.strip() for entry in value for part in entry.split(",") if part.strip()]


@router.get("/catalogue")
async def public_catalogue(filters: Annotated[SearchQuery, Query()]) -> SearchResult:
    """Read the public menu using city-centre delivery estimates."""
    return await commerce.search_catalog(None, filters)


@router.get("/restaurants")
async def restaurants(identity: Identity, filters: Annotated[SearchQuery, Query()]) -> SearchResult:
    return await commerce.search_catalog(identity.id, filters)


@router.get("/restaurants/{restaurant_id}/menu")
async def menu(
    restaurant_id: str, identity: Identity, filters: Annotated[SearchQuery, Query()]
) -> SearchResult:
    return await commerce.search_catalog(identity.id, filters, restaurant_id)


@router.get("/cart")
async def cart(identity: Identity) -> Cart:
    return await commerce.view_cart(identity.id)


@router.post("/cart/items")
async def add(body: Item, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "add", body.dish_id, body.quantity)


class QuantityBody(Input):
    quantity: int = Field(strict=True, ge=1, le=50)


@router.put("/cart/items/{dish_id}")
async def set_quantity(dish_id: str, body: QuantityBody, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "set", dish_id, body.quantity)


@router.post("/cart/items/{dish_id}/decrement")
async def decrement(dish_id: str, body: QuantityBody, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "decrement", dish_id, body.quantity)


@router.delete("/cart/items/{dish_id}")
async def remove(dish_id: str, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "remove", dish_id)


@router.delete("/cart")
async def clear(identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "clear")


@router.post("/cart/items/{dish_id}/swap")
async def swap(dish_id: str, body: Swap, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "swap", dish_id, replacement=body.replacement)


@router.put("/cart")
async def replace(body: Items, identity: Identity) -> Cart:
    return await commerce.edit_cart(identity.id, "replace", items=body.items)


@router.post("/orders/preview")
async def preview(identity: Identity, body: Payment | None = None) -> Preview:
    if body is None and identity.scope == "browser":
        raise DomainError("PAYMENT_REQUIRED", "Choose a payment method to review your order.")
    return await commerce.preview(identity.id, body.paymentMethod if body else "COD")


@router.post("/orders")
async def place(body: Consent, identity: Identity) -> Placement | Challenge:
    return await commerce.place(identity.id, body.confirmation, body.challenge)


@router.get("/orders")
async def orders(identity: Identity) -> list[Placement]:
    return await commerce.history(identity.id)


@router.get("/orders/{order_id}")
async def track(order_id: str, identity: Identity) -> Tracking:
    return await commerce.track(identity.id, order_id)


@router.post("/orders/{order_id}/cancel")
async def cancel(order_id: str, identity: Identity, body: Reason | None = None) -> Placement:
    return await commerce.cancel(identity.id, order_id, body.reason if body else None)


def sse(event: str, payload: dict, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def stream(gen: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/events")
async def events(
    request: Request, identity: Identity, orderId: str | None = None
) -> StreamingResponse:
    if orderId:
        await commerce.track(identity.id, orderId)
    try:
        cursor = max(0, int(request.headers.get("last-event-id", "0")))
    except ValueError:
        cursor = 0

    async def generate() -> AsyncIterator[str]:
        nonlocal cursor
        while not await request.is_disconnected():
            async with Session() as session:
                credential = await session.get(Credential, identity.digest)
                if credential is None or credential.expires <= now():
                    return
                query = (
                    select(OrderEvent)
                    .where(OrderEvent.user_id == identity.id, OrderEvent.id > cursor)
                    .order_by(OrderEvent.id)
                    .limit(100)
                )
                if orderId:
                    query = query.where(OrderEvent.order_id == orderId)
                rows = list(await session.scalars(query))
            for event in rows:
                cursor = event.id
                yield sse(
                    "order",
                    commerce.event_model(event).model_dump() | {"orderId": event.order_id},
                    cursor,
                )
            if not rows:
                yield ": keepalive\n\n"
                await asyncio.sleep(2)

    return stream(generate())
