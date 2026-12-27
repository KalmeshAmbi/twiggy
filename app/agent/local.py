"""Limited catalogue assistant for local use when Gemini is unconfigured."""

import re
from collections.abc import AsyncIterator

from mcp import ClientSession

from app.agent.conversation import offline_answer, permits_cart_tools
from app.commerce.schemas import Cart
from app.policies import Profile


async def local_reply(
    session: ClientSession, history: list, state: dict, message: str, cart: Cart, profile: Profile
) -> AsyncIterator[tuple[str, dict]]:
    from app.agent import answer, call, visible

    yield "local", {"message": "Local menu assistant · Gemini is offline"}
    text = message.casefold().strip()
    if re.search(r"\b(?:how|help)\b", text):
        yield answer(history, offline_answer(message))
        return
    if re.search(r"\b(?:where|status|track)\b", text) and re.search(
        r"\b(?:food|order|delivery)\b", text
    ):
        orders, trace, blocked = await call(session, "order_history", {})
        yield "tool", trace
        if blocked or not orders:
            yield answer(
                history, "Which order would you like to track? Your order history is empty."
            )
            return
        order, trace, blocked = await call(
            session, "track_order", {"orderId": orders[0]["orderId"]}
        )
        yield "tool", trace
        if not blocked:
            yield "order", order
            yield answer(
                history, "Your latest order is " + order["status"].lower().replace("_", " ") + "."
            )
        return

    placing = bool(re.search(r"\b(?:order|checkout|preview|mangao|mangwana)\b", text))
    placing = placing or bool(
        re.search(r"\b(?:get me|bring me|for two|for three|for four|for \d+)\b", text)
    )
    change = re.search(r"\b(?:make it|add|another|one more)\s*(two|three|\d+|one more)?\b", text)
    args: dict = {}
    action = ""
    if re.search(r"\b(?:preview|checkout|review my (?:cart|bag))\b", text):
        action = "preview_order"
    elif "usual" in text:
        usual, trace, blocked = await call(session, "get_usual", {})
        yield "tool", trace
        if not placing and usual and not blocked:
            yield answer(
                history, "Your usual is " + ", ".join(item["name"] for item in usual) + "."
            )
            return
        if blocked or not usual or cart.items:
            yield answer(
                history,
                "Which dish would you like? I need a compatible past order and an empty cart to repeat it.",
            )
            return
        action = "replace_cart"
        args = {
            "items": [{"dishId": item["dishId"], "quantity": item["quantity"]} for item in usual]
        }
    elif re.search(r"\b(?:swap|replace)\b", text) and "less spicy" in text:
        matches = [
            item for item in cart.items if "paneer" in item.name.lower() or len(cart.items) == 1
        ]
        if len(matches) != 1 or not matches[0].spiceLevel:
            yield answer(history, "Which dish should I swap for a milder one?")
            return
        original = matches[0]
        menu, trace, blocked = await call(
            session,
            "get_menu",
            {
                "restaurantId": original.restaurantId,
                "maxSpiceLevel": original.spiceLevel - 1,
                "openNow": True,
                "sort": "price",
            },
        )
        yield "tool", trace
        if blocked or not menu["dishes"]:
            yield answer(
                history,
                "I found no milder match at this restaurant. Would you like to look elsewhere?",
            )
            return
        action = "swap_cart_item"
        args = {"dishId": original.dishId, "replacementDishId": menu["dishes"][0]["dishId"]}
    elif change and re.search(r"\b(?:make it|one more|another)\b", text):
        last = state.get("lastReferencedDish")
        items = [item for item in cart.items if item.dishId == last or len(cart.items) == 1]
        if len(items) != 1:
            yield answer(history, "Which dish would you like to change?")
            return
        item = items[0]
        amount = change[1] or ""
        quantity = {"two": 2, "three": 3}.get(
            amount, int(amount) if amount.isdigit() else item.quantity + 1
        )
        action = "set_quantity"
        args = {"dishId": item.dishId, "quantity": quantity}
    elif re.search(r"\b(?:bag|cart)\b", text) and not placing:
        yield answer(
            history, f"Your cart has {len(cart.items)} different dishes. Total ₹{cart.total:.2f}."
        )
        return
    else:
        filters: dict = {"pageSize": 6}
        cuisine = re.search(
            r"\b(south indian|north indian|chinese|street food|desserts?|healthy|seafood)\b", text
        )
        restaurant = re.search(r"\bfrom ([a-z ]+ \d+)\b", text)
        if restaurant:
            filters["query"] = restaurant[1]
        if cuisine:
            filters["cuisine"] = "Desserts" if cuisine[1].startswith("dessert") else cuisine[1]
        dish = re.search(
            r"\b(?:paneer|chicken|egg|prawn|masala|veg|fish)?\s*(?:biryani|dosas?|fried rice|curry|noodles|idli|paneer|vada|upma|sambar|rice|pulao|thali|gulab jamun)\b",
            text,
        )
        if dish:
            filters["query"] = dish[0].strip().removesuffix("s")
        if re.search(r"\b(?:spicy|teekha|tikha|masaledar)\b", text):
            filters["minSpiceLevel"] = 3
        if re.search(r"\b(?:mild|less spicy|light)\b", text):
            filters.pop("minSpiceLevel", None)
            filters["maxSpiceLevel"] = 2
        if not (
            cuisine
            or restaurant
            or dish
            or len(filters) > 1
            or re.search(r"\b(?:jain|vegetarian|veg|lunch|dinner|breakfast|snack|hungry)\b", text)
        ):
            yield answer(history, "What cuisine or dish are you in the mood for?")
            return
        if "including closed" in text and not placing:
            filters["openNow"] = False
        if (
            profile.budget
            and not placing
            and not re.search(r"\b(?:under|below|within|budget|at most|ke andar|se kam)\b", text)
        ):
            filters["maxPrice"] = float(profile.budget)
        found, trace, blocked = await call(session, "search_restaurants", filters)
        yield "tool", trace
        if blocked or not found["dishes"]:
            yield answer(
                history,
                "I found no matching dishes within your preferences and opening hours. Would you like to try a different dish?",
            )
            return
        state["candidates"] = found["dishes"]
        yield "dishes", {"dishes": found["dishes"], "total": found["total"]}
        if not placing or not permits_cart_tools(message):
            yield answer(history, "Here are matching dishes. Choose one to add it to your cart.")
            return
        quantity_match = re.search(
            r"\b(\d+)\s+(?:paneer|chicken|dosa|biryani|idli|rice|vada|portions?)\b", text
        )
        portions = re.search(r"\bfor (two|three|four|\d+)\b", text)
        quantity = 1
        if quantity_match:
            quantity = int(quantity_match[1])
        elif portions:
            quantity = {"two": 2, "three": 3, "four": 4}.get(
                portions[1], int(portions[1]) if portions[1].isdigit() else 1
            )
        action = "add_to_cart"
        args = {"dishId": found["dishes"][0]["dishId"], "quantity": quantity}

    if not permits_cart_tools(message):
        yield answer(history, "What would you like me to change in the cart?")
        return
    if action != "preview_order":
        result, trace, blocked = await call(session, action, args)
        yield "tool", trace
        if blocked:
            yield answer(history, result["error"])
            return
        yield "cart", result
        state["lastReferencedDish"] = args.get("replacementDishId", args.get("dishId"))
        if not placing:
            yield answer(
                history,
                f"Cart updated. The total is ₹{result['total']:.2f}. Say “preview” to review your order.",
            )
            return
    preview, trace, blocked = await call(session, "preview_order", {})
    yield "tool", trace
    if blocked:
        yield answer(history, preview["error"])
        return
    yield "preview", visible(preview)
    state["approval"] = {
        key: preview[key] for key in ("confirmationId", "expiresAt", "cartVersion")
    }
    yield answer(
        history, "Review your order above. Say “yes” to confirm or tell me what to change."
    )
