import argparse
import asyncio
from typing import Any

import httpx
from mcp import ClientSession

from app.config import settings
from app.mcp_server.client import connect

REQUIRED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


async def tool(session: ClientSession, name: str, **args: Any) -> Any:
    reply = await session.call_tool(name, args)
    if reply.isError or reply.structuredContent is None:
        raise RuntimeError(f"{name}: {reply.content}")
    return reply.structuredContent


async def run(base: str, place: bool = True) -> None:
    async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
        issue = await client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500},
        )
        issue.raise_for_status()
        assert set(issue.json()) == {"token"}
        token = issue.json()["token"]
    async with connect(token, base + "/mcp") as session:
        names = {entry.name for entry in (await session.list_tools()).tools}
        assert REQUIRED_TOOLS <= names
        print(f"Discovered {len(names)} tools on {base}/mcp.")
        # Scope selection to an official restaurant whose hours permit ordering at test time.
        result = await tool(session, "search_restaurants", maxPrice=500, pageSize=1)
        if not result["dishes"]:
            print(
                "Catalogue is outside service hours. Discovery and closed-menu reading succeeded."
            )
            await tool(session, "get_menu", restaurantId="R001", openNow=False)
            return
        dish = result["dishes"][0]
        await tool(session, "get_menu", restaurantId=dish["restaurantId"])
        if not place:
            return
        cart = await tool(session, "add_to_cart", dishId=dish["dishId"], quantity=1)
        assert cart["checkoutEligible"] and cart["total"] <= 500
        preview = await tool(session, "preview_order")
        result = await tool(session, "place_order", confirmationId=preview["confirmationId"])
        order = await tool(session, "track_order", orderId=result["orderId"])
        assert order["timeline"][0]["status"] == "PLACED"
        print(f"Placed and tracked simulated order {result['orderId']}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Probe a running Twiggy Streamable HTTP endpoint.")
    parser.add_argument("--base", default=settings().base_url)
    parser.add_argument("--discovery-only", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.base.rstrip("/"), not args.discovery_only))
