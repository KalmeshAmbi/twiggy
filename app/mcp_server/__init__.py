from contextvars import ContextVar
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import Field, StrictInt
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from app import commerce
from app.auth import authenticate, bearer, validate_origin
from app.commerce.schemas import (
    Cart,
    CheckoutResult,
    Item,
    PaymentMethod,
    Placement,
    Preview,
    Search,
    SearchResult,
    Tracking,
)
from app.config import settings
from app.policies import Diet, DomainError


class CommerceMCP(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            return await super().call_tool(name, arguments)
        except ToolError as exc:
            error = exc.__cause__
            if isinstance(error, DomainError):
                code, message = error.code, str(error)
            elif isinstance(error, ValueError):
                code, message = "INVALID_ARGUMENTS", "Supply valid tool arguments."
            else:
                code, message = "TOOL_ERROR", "The tool could not complete the request."
            return CallToolResult(
                isError=True,
                structuredContent={"code": code, "message": message},
                content=[TextContent(type="text", text=f"{code}: {message}")],
            )


config = settings()
mcp = CommerceMCP(
    "Twiggy Commerce",
    instructions="Use preview_order before placement and show the complete preview to the user. "
    "Obtain explicit approval before place_order and show any high-value warning.",
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        allowed_hosts=list(
            {
                "localhost:*",
                "127.0.0.1:*",
                "web:*",
                urlparse(config.base_url).netloc,
                urlparse(config.mcp_url).netloc,
            }
        ),
        allowed_origins=config.allowed_origins,
    ),
)
current_user: ContextVar[str] = ContextVar("mcp_user")
Quantity = Annotated[StrictInt, Field(ge=1, le=50)]


@mcp.tool()
async def search_restaurants(
    query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    diet: Diet | None = None,
    veg: bool | None = None,
    jainFriendly: bool | None = None,
    maxPrice: Decimal | None = None,
    minRating: float | None = None,
    maxEtaMinutes: int | None = None,
    spiceLevel: int | None = None,
    excludeAllergens: list[str] | None = None,
    openNow: bool = True,
    page: int = 1,
    pageSize: int = 12,
    sort: Literal["rating", "price", "eta"] = "rating",
    minSpiceLevel: int | None = None,
    maxSpiceLevel: int | None = None,
    available: bool | None = None,
) -> SearchResult:
    """Search matching dishes and restaurants. Combine filters on each individual dish."""
    filters = Search.model_validate(vars() | {"excludeAllergens": excludeAllergens or []})
    return await commerce.search_catalog(current_user.get(), filters)


@mcp.tool()
async def get_menu(
    restaurantId: str,
    query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    diet: Diet | None = None,
    veg: bool | None = None,
    jainFriendly: bool | None = None,
    maxPrice: Decimal | None = None,
    minRating: float | None = None,
    maxEtaMinutes: int | None = None,
    spiceLevel: int | None = None,
    excludeAllergens: list[str] | None = None,
    openNow: bool = False,
    page: int = 1,
    pageSize: int = 30,
    sort: Literal["rating", "price", "eta"] = "rating",
    minSpiceLevel: int | None = None,
    maxSpiceLevel: int | None = None,
    available: bool | None = None,
) -> SearchResult:
    """List a restaurant's compatible dishes, including their availability and ETA."""
    args = vars().copy()
    args.pop("restaurantId")
    args["excludeAllergens"] = excludeAllergens or []
    return await commerce.search_catalog(
        current_user.get(), Search.model_validate(args), restaurantId
    )


@mcp.tool()
async def add_to_cart(dishId: str, quantity: Quantity = 1) -> Cart:
    """Add a known dish ID. Ask before replacing a cart from a different restaurant."""
    return await commerce.edit_cart(current_user.get(), "add", dishId, quantity)


@mcp.tool()
async def set_quantity(dishId: str, quantity: Quantity) -> Cart:
    """Set the quantity of an existing cart item."""
    return await commerce.edit_cart(current_user.get(), "set", dishId, quantity)


@mcp.tool()
async def decrement_quantity(dishId: str, quantity: Quantity = 1) -> Cart:
    """Subtract quantity from an existing item, removing it when depleted."""
    return await commerce.edit_cart(current_user.get(), "decrement", dishId, quantity)


@mcp.tool()
async def remove_from_cart(dishId: str) -> Cart:
    """Remove a dish by ID."""
    return await commerce.edit_cart(current_user.get(), "remove", dishId)


@mcp.tool()
async def clear_cart() -> Cart:
    """Empty the cart."""
    return await commerce.edit_cart(current_user.get(), "clear")


@mcp.tool()
async def swap_cart_item(dishId: str, replacementDishId: str) -> Cart:
    """Atomically replace an item, preserving quantity. Ask before switching restaurants."""
    return await commerce.edit_cart(
        current_user.get(), "swap", dishId, replacement=replacementDishId
    )


@mcp.tool()
async def replace_cart(items: list[Item]) -> Cart:
    """Atomically replace the entire cart. Obtain permission before changing restaurants."""
    return await commerce.edit_cart(current_user.get(), "replace", items=items)


@mcp.tool()
async def view_cart() -> Cart:
    """Read the current cart, warnings, version and payable total."""
    return await commerce.view_cart(current_user.get())


@mcp.tool()
async def preview_order(paymentMethod: PaymentMethod = "COD") -> Preview:
    """Validate and preview the complete order. Render it before requesting approval."""
    return await commerce.preview(current_user.get(), paymentMethod)


@mcp.tool()
async def place_order(confirmationId: str) -> CheckoutResult:
    """Submit the preview ID after explicit customer approval."""
    return CheckoutResult(await commerce.place(current_user.get(), confirmationId))


@mcp.tool()
async def confirm_high_value_order(confirmationId: str, challengeId: str) -> CheckoutResult:
    """Submit the warning challenge only after a new explicit approval of the displayed total."""
    return CheckoutResult(await commerce.place(current_user.get(), confirmationId, challengeId))


@mcp.tool()
async def track_order(orderId: str) -> Tracking:
    """Read current status, event history and cancellation eligibility for an owned order."""
    return await commerce.track(current_user.get(), orderId)


@mcp.tool()
async def cancel_order(
    orderId: str, reason: Annotated[str, Field(max_length=200)] | None = None
) -> Placement:
    """Cancel an eligible order when the customer requests cancellation."""
    return await commerce.cancel(current_user.get(), orderId, reason)


@mcp.tool()
async def order_history() -> list[Placement]:
    """Return recent orders owned by the current customer."""
    return await commerce.history(current_user.get())


@mcp.tool()
async def get_usual() -> list[commerce.CartItem]:
    """Read compatible items and quantities from the latest delivered order."""
    return await commerce.usual(current_user.get())


transport = mcp.streamable_http_app()


class AuthenticatedMCP:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        if request.url.path != "/mcp":
            await Response(status_code=404)(scope, receive, send)
            return
        try:
            validate_origin(request)
            principal = await authenticate(
                bearer(request.headers.get("authorization", "")), {"commerce"}
            )
        except DomainError as exc:
            headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
            await JSONResponse(
                {"code": exc.code, "message": str(exc)}, status_code=exc.status, headers=headers
            )(scope, receive, send)
            return
        marker = current_user.set(principal.id)
        try:
            await transport(scope, receive, send)
        finally:
            current_user.reset(marker)
