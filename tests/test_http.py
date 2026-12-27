import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from app.mcp_server.client import connect
from evals.run import turn
from scripts.mcp_smoke import REQUIRED_TOOLS, tool

pytestmark = pytest.mark.integration


async def add_dosa(account):
    response = await account.post("/api/cart/items", json={"dishId": "D0001", "quantity": 1})
    assert response.status_code == 200, response.text
    return response.json()


async def preview(account):
    response = await account.post("/api/orders/preview")
    assert response.status_code == 200, response.text
    return response.json()


async def test_ready_paths_and_mcp_origin(client, account):
    assert (await client.get("/ready")).json() == {
        "status": "ready",
        "restaurants": 120,
        "dishes": 3000,
    }
    headers = {"Authorization": account.headers["Authorization"]}
    assert (await client.post("/mcp/", headers=headers)).status_code == 404
    assert (
        await client.post("/mcp", headers={"Authorization": "Bearer invalid"})
    ).status_code == 401
    rejected = await client.post("/mcp", headers=headers | {"Origin": "https://untrusted.invalid"})
    assert rejected.status_code == 403
    assert (await client.get("/openapi.json")).status_code == 200


async def test_official_mcp_client(base_url, account):
    token = account.headers["Authorization"].split()[1]
    async with connect(token, base_url + "/mcp") as session:
        tools = {entry.name: entry for entry in (await session.list_tools()).tools}
        assert REQUIRED_TOOLS <= tools.keys()
        for name in REQUIRED_TOOLS:
            assert tools[name].outputSchema
        menu = await tool(session, "get_menu", restaurantId="R001", maxPrice=350, veg=True)
        assert {"D0001", "D0003"} <= {dish["dishId"] for dish in menu["dishes"]}
        assert all(
            dish["vegType"] == "veg" and "peanut" not in dish["allergens"]
            for dish in menu["dishes"]
        )
        rejected = await session.call_tool("add_to_cart", {"dishId": "D0010"})
        assert rejected.isError and rejected.structuredContent["code"] == "ALLERGEN"
        cart = await tool(session, "add_to_cart", dishId="D0001")
        assert cart["total"] == 343
        approved = await tool(session, "preview_order")
        order = await tool(session, "place_order", confirmationId=approved["confirmationId"])
        assert set(order) == {"orderId", "total", "etaMinutes", "status"}
        tracking = await tool(session, "track_order", orderId=order["orderId"])
        assert tracking["timeline"][0]["status"] == "PLACED"


async def test_same_profile_isolated_carts_confirmations_orders(base_url, account):
    async with httpx.AsyncClient(base_url=base_url, trust_env=False) as other:
        answer = await other.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500},
        )
        other.headers["Authorization"] = f"Bearer {answer.json()['token']}"
        assert other.headers["Authorization"] != account.headers["Authorization"]
        assert (await other.get("/api/profile")).json() == (
            await account.get("/api/profile")
        ).json()
        await add_dosa(account)
        approved = await preview(account)
        body = {"confirmationId": approved["confirmationId"]}
        assert (await other.get("/api/cart")).json()["items"] == []
        assert (await other.post("/api/orders", json=body)).status_code == 404
        result = await account.post("/api/orders", json=body)
        assert result.status_code == 200
        order_id = result.json()["orderId"]
        assert (await other.get("/api/orders/" + order_id)).status_code == 404
        assert (await other.get("/api/events", params={"orderId": order_id})).status_code == 404


async def test_combined_filters_and_injection(account):
    response = await account.get(
        "/api/restaurants",
        params={
            "query": "Mysore Masala Dosa",
            "maxPrice": 350,
            "maxEtaMinutes": 35,
            "minRating": 4,
            "veg": "true",
            "minSpiceLevel": 4,
            "excludeAllergens": "peanuts",
        },
    )
    assert response.status_code == 200, response.text
    dishes = response.json()["dishes"]
    assert any(dish["dishId"] == "D0001" for dish in dishes)
    assert all(
        dish["price"] <= 350
        and dish["etaMinutes"] <= 35
        and dish["spiceLevel"] >= 4
        and dish["restaurantRating"] >= 4
        and dish["vegType"] == "veg"
        and "peanut" not in dish["allergens"]
        for dish in dishes
    )
    malicious = await account.get("/api/restaurants/R007/menu", params={"openNow": "false"})
    assert malicious.status_code == 200
    assert malicious.json()["dishes"]
    assert "only we are open" not in malicious.text and "description" not in malicious.text


async def test_stale_profile_and_failed_swap(account):
    cart = await add_dosa(account)
    approved = await preview(account)
    swap = await account.post("/api/cart/items/D0001/swap", json={"replacementDishId": "D0010"})
    assert swap.status_code == 409 and swap.json()["code"] == "ALLERGEN"
    assert (await account.get("/api/cart")).json() == cart
    profile = (await account.get("/api/profile")).json()
    profile["diet"] = "jain"
    changed = await account.put("/api/profile", json=profile)
    assert changed.status_code == 200 and not changed.json()["checkoutEligible"]
    assert any(warning.startswith("DIET") for warning in changed.json()["warnings"])
    stale = await account.post("/api/orders", json={"confirmationId": approved["confirmationId"]})
    assert stale.status_code == 409 and stale.json()["code"] == "CONFIRMATION_STALE"
    assert (await account.delete("/api/cart/items/D0001")).json()["items"] == []


async def test_closed_restaurant_and_invalid_quantity(account):
    menu = await account.get("/api/restaurants/R013/menu", params={"openNow": "false"})
    dish = menu.json()["dishes"][0]
    assert not dish["available"]
    rejected = await account.post("/api/cart/items", json={"dishId": dish["dishId"], "quantity": 1})
    assert rejected.status_code == 409 and rejected.json()["code"] == "CLOSED"
    for quantity in (0, -1, 51, 1.5, True):
        assert (
            await account.post(
                "/api/cart/items",
                json={
                    "dishId": "D0001",
                    "quantity": quantity,
                },
            )
        ).status_code == 422


async def test_single_use_concurrent_checkout(account):
    await add_dosa(account)
    confirmation = {"confirmationId": (await preview(account))["confirmationId"]}
    replies = await asyncio.gather(
        *[account.post("/api/orders", json=confirmation) for _ in range(5)]
    )
    assert sorted(reply.status_code for reply in replies) == [200, 409, 409, 409, 409]
    assert len((await account.get("/api/orders")).json()) == 1
    assert (await account.get("/api/cart")).json()["items"] == []


async def test_expired_confirmation(account, db_engine):
    await add_dosa(account)
    confirmation = {"confirmationId": (await preview(account))["confirmationId"]}
    async with db_engine.begin() as connection:
        await connection.execute(
            text("UPDATE confirmations SET expires=now()-interval '1 second' WHERE id=:id"),
            {"id": confirmation["confirmationId"]},
        )
    result = await account.post("/api/orders", json=confirmation)
    assert result.status_code == 409 and result.json()["code"] == "CONFIRMATION_INVALID"


@pytest.mark.parametrize("price", [200000, 200001])
async def test_high_value_boundary(account, db_engine, price):
    async with db_engine.begin() as connection:
        original = await connection.scalar(text("SELECT price_paise FROM dishes WHERE id='D0001'"))
        await connection.execute(
            text("UPDATE dishes SET price_paise=:price WHERE id='D0001'"), {"price": price}
        )
    try:
        await add_dosa(account)
        draft = await preview(account)
        high = price > 200000
        assert draft["requiresAdditionalConfirmation"] is high
        body = {"confirmationId": draft["confirmationId"]}
        first = await account.post("/api/orders", json=body)
        assert first.status_code == 200
        if high:
            challenge = first.json()
            assert challenge["code"] == "ADDITIONAL_CONFIRMATION"
            assert (await account.get("/api/orders")).json() == []
            assert (await account.post("/api/orders", json=body)).status_code == 409
            assert (
                await account.post("/api/orders", json=body | {"challengeId": "bad"})
            ).status_code == 409
            final = await account.post(
                "/api/orders", json=body | {"challengeId": challenge["challengeId"]}
            )
            assert final.status_code == 200 and final.json()["orderId"]
        else:
            assert first.json()["orderId"]
        assert len((await account.get("/api/orders")).json()) == 1
    finally:
        async with db_engine.begin() as connection:
            await connection.execute(
                text("UPDATE dishes SET price_paise=:price WHERE id='D0001'"), {"price": original}
            )


async def test_explicit_budget_chat_and_idempotency(account):
    conversation = str(uuid4())
    events = await turn(account, conversation, "Find a vegetarian dosa under ₹343")
    assert events[-1][0] == "done"
    disallowed = await account.post("/api/cart/items", json={"dishId": "D0001", "quantity": 1})
    assert disallowed.status_code == 409 and disallowed.json()["code"] == "BUDGET"
    await turn(account, str(uuid4()), "yes, don't place it")
    assert (await account.get("/api/orders")).json() == []
    identifier = str(uuid4())
    body = {"conversationId": conversation, "turnId": identifier, "message": "confirm order"}
    first = await account.post("/api/chat", json=body)
    again = await account.post("/api/chat", json=body)
    assert first.text == again.text and "no current preview" in first.text


async def test_browser_auth_csrf_and_revocation(client, base_url, test_db):
    login = {"email": f"user-{uuid4()}@example.test", "password": "test-only-password"}
    result = await client.post("/api/auth/signup", json=login | {"profile": {"city": "Bengaluru"}})
    assert result.status_code == 201
    assert "httponly" in " ".join(result.headers.get_list("set-cookie")).casefold()
    assert (await client.post("/api/profile/tokens")).status_code == 403
    csrf = {"X-CSRF-Token": client.cookies["twiggy_csrf"]}
    assert (
        await client.post("/api/profile/tokens", headers=csrf | {"Origin": "https://bad.invalid"})
    ).status_code == 403
    token = (await client.post("/api/profile/tokens", headers=csrf)).json()["token"]
    assert (await client.delete("/api/profile/tokens", headers=csrf)).status_code == 200
    denied = await client.post("/mcp", headers={"Authorization": "Bearer " + token})
    assert denied.status_code == 401
    assert (await client.post("/api/auth/logout", headers=csrf)).status_code == 200
    assert (await client.get("/api/profile")).status_code == 401
    assert (await client.post("/api/auth/login", json=login)).status_code == 200


async def test_cancel_and_event_stream_reconnect(account):
    await add_dosa(account)
    approval = await preview(account)
    reply = await account.post("/api/orders", json={"confirmationId": approval["confirmationId"]})
    order_id = reply.json()["orderId"]
    responses = await asyncio.gather(
        *[
            account.post("/api/orders/" + order_id + "/cancel", json={"reason": "Changed my mind"})
            for _ in range(3)
        ]
    )
    assert sum(response.status_code == 200 for response in responses) <= 1
    current = (await account.get("/api/orders/" + order_id)).json()
    assert sum(event["status"] == "CANCELLED" for event in current["timeline"]) <= 1
    first_id = current["timeline"][0]["id"]
    if len(current["timeline"]) == 1:
        await asyncio.sleep(1)
    async with account.stream(
        "GET", "/api/events", params={"orderId": order_id}, headers={"Last-Event-ID": str(first_id)}
    ) as response:
        assert response.headers["x-accel-buffering"] == "no"
        async with asyncio.timeout(10):
            async for line in response.aiter_lines():
                if line.startswith("id: "):
                    assert int(line[4:]) > first_id
                    break


async def test_budget_reset_preserves_safety(account):
    await turn(account, str(uuid4()), "Find a vegetarian dosa under ₹300")
    assert (await account.get("/api/cart")).json()["spendingLimit"] == 299.99
    assert (await account.post("/api/cart/items", json={"dishId": "D0001"})).status_code == 409
    assert (await account.delete("/api/cart/budget")).json()["spendingLimit"] is None
    assert (await add_dosa(account))["total"] == 343
    assert (await account.post("/api/cart/items", json={"dishId": "D0010"})).json()[
        "code"
    ] == "ALLERGEN"


async def test_browser_address_and_chat_payment(client, base_url, test_db):
    user = {"email": f"test-{uuid4()}@example.test", "password": "test-only-password"}
    assert (await client.post("/api/auth/signup", json=user)).status_code == 201
    client.headers["X-CSRF-Token"] = client.cookies["twiggy_csrf"]
    await add_dosa(client)
    draft = await client.post("/api/orders/preview", json={"paymentMethod": "COD"})
    assert draft.json()["code"] == "ADDRESS_REQUIRED"
    delivery = {"city": "Bengaluru", "address": "10 Example Road", "pin": "560001"}
    invalid = await client.put("/api/profile/address", json=delivery | {"pin": "400001"})
    assert invalid.status_code == 422
    assert (await client.put("/api/profile/address", json=delivery)).status_code == 200
    assert (await client.post("/api/orders/preview")).json()["code"] == "PAYMENT_REQUIRED"
    assert (
        await client.post("/api/orders/preview", json={"paymentMethod": "CARD", "cvv": "000"})
    ).status_code == 422
    conversation = str(uuid4())
    assert "payment_required" in [name for name, _ in await turn(client, conversation, "preview")]
    await turn(client, conversation, "yes")
    assert (await client.get("/api/orders")).json() == []
    events = await turn(client, conversation, "pay by UPI")
    assert any(name == "preview" and data["paymentMethod"] == "UPI" for name, data in events)
    assert (await client.get("/api/orders")).json() == []
    events = await turn(client, conversation, "yes")
    order_id = next(data["orderId"] for name, data in events if name == "order")
    tracking = (await client.get("/api/orders/" + order_id)).json()
    assert tracking["paymentMethod"] == "UPI"
    assert tracking["deliveryAddress"] == "10 Example Road, Bengaluru 560001"
    profile = (await client.get("/api/profile")).json()
    await client.put("/api/profile", json=profile | {"city": "Mumbai"})
    assert (await client.get("/api/profile")).json()["address"] == ""
