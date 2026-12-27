import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import UUID

import httpx
from google import genai
from google.genai import errors, types
from google.genai.client import AsyncClient
from mcp import ClientSession
from sqlalchemy import delete, select

from app import auth, commerce
from app.agent.constraints import CANCEL, CONFIRM, HIGH_CONFIRM, NEGATION, read_constraints
from app.agent.conversation import commerce_turn, offline_answer, permits_cart_tools
from app.agent.local import local_reply
from app.commerce.schemas import Cart
from app.config import settings
from app.db import Session
from app.db.models import Conversation, Credential
from app.mcp_server.client import connect
from app.policies import DomainError, Profile, now

LOGGER = logging.getLogger(__name__)
PROMPT = Path(__file__).with_name("prompt_v2.txt").read_text(encoding="utf-8")
HIDDEN = {"confirmationId", "challengeId", "token", "password", "authorization"}
ACTIONS = {
    "add_to_cart",
    "set_quantity",
    "decrement_quantity",
    "remove_from_cart",
    "clear_cart",
    "swap_cart_item",
    "replace_cart",
    "cancel_order",
    "preview_order",
}
SERVER_APPROVAL = {"place_order", "confirm_high_value_order"}


def valid_id(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise DomainError("INVALID_ID", "Use a valid conversation and turn ID.") from exc


def visible(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: visible(item) for key, item in value.items() if key not in HIDDEN}
    if isinstance(value, list):
        return [visible(item) for item in value]
    return value


async def claim(
    user_id: str, conversation_id: str, turn_id: str, message: str
) -> tuple[dict, list, bool]:
    async with Session.begin() as session:
        await commerce.owner(session, user_id, lock=True)
        conversation = await session.get(Conversation, conversation_id)
        at = now()
        if conversation is None:
            conversation = Conversation(
                id=conversation_id,
                user_id=user_id,
                title=message[:85],
                updated=at,
                state={},
                messages=[],
            )
            session.add(conversation)
        if conversation.user_id != user_id:
            raise DomainError("CONVERSATION_NOT_FOUND", "Conversation was not found.", 404)
        state = dict(conversation.state)
        messages = list(conversation.messages)
        if turn_id in state.get("turns", {}):
            if state["turns"][turn_id]["message"] != message:
                raise DomainError(
                    "TURN_CONFLICT", "That turn ID already has a different message.", 409
                )
            return state, messages, True
        if state.get("lease") and datetime.fromisoformat(state["lease"]) > at:
            raise DomainError("TURN_ACTIVE", "Wait for the current Genie reply.", 409)
        state["lease"] = (at + timedelta(seconds=100)).isoformat()
        state["activeTurn"] = turn_id
        state["turns"] = dict(list(state.get("turns", {}).items())[-199:]) | {
            turn_id: {"message": message, "events": None}
        }
        conversation.state = state
        conversation.updated = at
        return state, messages, False


async def finish(
    user_id: str,
    conversation_id: str,
    turn_id: str,
    state: dict,
    history: list,
    events: list,
    complete: bool,
) -> None:
    async with Session.begin() as session:
        await commerce.owner(session, user_id, lock=True)
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None or conversation.state.get("activeTurn") != turn_id:
            return
        state.pop("lease", None)
        state.pop("activeTurn", None)
        if not complete:
            state.pop("approval", None)
            events = [
                (
                    "error",
                    {
                        "message": "This turn was interrupted. Check your cart or orders before retrying."
                    },
                )
            ]
        state["turns"][turn_id]["events"] = events
        conversation.state = state
        conversation.messages = history[-60:]
        conversation.updated = now()


async def conversations(user_id: str) -> list[dict]:
    async with Session() as session:
        rows = await session.scalars(
            select(Conversation)
            .where(Conversation.user_id == user_id)
            .order_by(Conversation.updated.desc())
            .limit(40)
        )
        return [
            {"id": row.id, "title": row.title, "updatedAt": row.updated.isoformat()} for row in rows
        ]


async def transcript(user_id: str, conversation_id: str) -> list[dict]:
    async with Session() as session:
        row = await session.get(Conversation, valid_id(conversation_id))
        if row is None or row.user_id != user_id:
            raise DomainError("CONVERSATION_NOT_FOUND", "Conversation was not found.", 404)
        return [
            {"role": message["role"], "content": message["content"]}
            for message in row.messages
            if message["role"] in {"user", "assistant"} and message.get("content")
        ]


async def call(session: ClientSession, name: str, args: dict) -> tuple[Any, dict, bool]:
    start = perf_counter()
    result = await session.call_tool(name, args)
    if result.isError:
        message = "The requested operation was blocked. Check the cart, filters or order."
        for entry in result.content:
            value = getattr(entry, "text", "")
            if value.startswith(f"Error executing tool {name}: "):
                reason = value.split(": ", 1)[1]
                if "\n" not in reason and len(reason) <= 350:
                    message = reason
        details = result.structuredContent or {}
        body: Any = {
            "error": details.get("message", message),
            "code": details.get("code", "TOOL_ERROR"),
        }
    else:
        body = result.structuredContent
        if body is None:
            body = {"result": [getattr(item, "text", "") for item in result.content]}
        if isinstance(body, dict) and set(body) == {"result"}:
            body = body["result"]
    summary = {}
    if isinstance(body, dict):
        for key in ("total", "etaMinutes", "status", "orderId", "version", "code", "error"):
            if key in body:
                summary[key] = body[key]
        if "dishes" in body:
            summary["dishIds"] = [dish["dishId"] for dish in body["dishes"]]
        if "items" in body:
            summary["dishIds"] = [item.get("dishId") for item in body["items"]]
    trace = {
        "name": name,
        "arguments": visible(args),
        "durationMs": round((perf_counter() - start) * 1000),
        "summary": summary,
        "blocked": bool(result.isError),
    }
    return body, trace, bool(result.isError)


def preview_text(body: dict) -> str:
    items = "; ".join(
        f"{item['quantity']} × {item['name']} at ₹{item['price']:,.2f}" for item in body["items"]
    )
    return (
        f"{items}. Subtotal ₹{body['subtotal']:,.2f}. Fees ₹{body['fees']:,.2f}. "
        f"Total ₹{body['total']:,.2f}. ETA {body['etaMinutes']} minutes. "
        f"Deliver to {body['deliveryAddress']}. Payment {body['paymentMethod']}. Confirm to continue."
    )


async def run_turn(
    identity: auth.Principal, bearer_token: str, conversation_id: str, turn_id: str, message: str
) -> AsyncIterator[tuple[str, dict]]:
    conversation_id, turn_id = valid_id(conversation_id), valid_id(turn_id)
    state, history, duplicate = await claim(identity.id, conversation_id, turn_id, message)
    if duplicate:
        old = state["turns"][turn_id]["events"]
        if old is None:
            yield (
                "error",
                {"message": "This turn already started. Check your cart before trying again."},
            )
        else:
            for name, data in old:
                yield name, data
        return

    clean_history = list(history)
    clean_history.append({"role": "user", "content": message})
    events: list[tuple[str, dict]] = []
    finished = False
    internal = not bearer_token
    if internal:
        async with Session.begin() as session:
            user = await commerce.owner(session, identity.id)
            bearer_token, _ = await auth.issue(session, user, "commerce", timedelta(minutes=3))
    try:
        async with asyncio.timeout(90):
            async for name, data in process(identity, bearer_token, state, clean_history, message):
                events.append((name, data))
                yield name, data
        finished = True
    except (DomainError, TimeoutError) as exc:
        state.pop("approval", None)
        detail = (
            str(exc)
            if isinstance(exc, DomainError)
            else "Genie took too long. Check your cart before retrying."
        )
        events.append(("error", {"message": detail}))
        yield events[-1]
        finished = True
    except Exception:
        LOGGER.warning("Genie turn failed", exc_info=False)
        state.pop("approval", None)
        events.append(
            (
                "error",
                {"message": "Genie could not complete this turn. Check your cart and try again."},
            )
        )
        yield events[-1]
        finished = True
    finally:

        async def cleanup() -> None:
            await finish(
                identity.id, conversation_id, turn_id, state, clean_history, events, finished
            )
            if internal:
                async with Session.begin() as session:
                    await session.execute(
                        delete(Credential).where(Credential.digest == auth.digest(bearer_token))
                    )

        await asyncio.shield(cleanup())


def answer(history: list, text: str) -> tuple[str, dict]:
    history.append({"role": "assistant", "content": text})
    return "text", {"delta": text}


def request_payment(state: dict, history: list, preview: dict) -> list[tuple[str, dict]]:
    state.pop("approval", None)
    state["paymentPending"] = preview["cartVersion"]
    return [
        (
            "payment_required",
            {"total": preview["total"], "deliveryAddress": preview["deliveryAddress"]},
        ),
        answer(history, "How would you like to pay? Choose cash on delivery, UPI or card."),
    ]


async def process(
    identity: auth.Principal, token: str, state: dict, history: list, message: str
) -> AsyncIterator[tuple[str, dict]]:
    approval = state.pop("approval", None)
    pending_payment = state.pop("paymentPending", None)
    method = re.fullmatch(
        r"(?:pay (?:by|with) )?(cod|cash on delivery|upi|card)[.!]?", message.strip(), re.I
    )
    payment = method[1].upper() if method else None
    if payment == "CASH ON DELIVERY":
        payment = "COD"
    confirm = bool(CONFIRM.fullmatch(message.strip()))
    high = bool(HIGH_CONFIRM.fullmatch(message.strip()))
    shopping = (
        bool(payment) or confirm or high or commerce_turn(message, state.get("mealContext", False))
    )
    config = settings()
    if message.strip().casefold() == "clear unverified restriction":
        state.pop("unverifiedRestriction", None)
        yield answer(
            history, "I’ve withdrawn the unverified request. Your saved preferences still apply."
        )
        return
    if re.fullmatch(
        r"(?:remove|clear|reset) (?:my |the )?(?:budget|spending limit|price limit)[.!]?",
        message.strip(),
        re.I,
    ):
        cart = await commerce.clear_budget(identity.id)
        yield "cart", cart.model_dump()
        yield answer(history, "I removed the spending limit for this order.")
        return
    if not shopping:
        if (
            config.llm_provider != "gemini"
            or not config.gemini_api_key
            or not config.gemini_api_key.get_secret_value()
        ):
            yield answer(history, offline_answer(message))
            yield "unavailable", {"reason": "Set TWIGGY_GEMINI_API_KEY to enable general chat."}
            return
        async for event in model_reply(
            config.gemini_api_key.get_secret_value(), config.llm_model, history, state, message
        ):
            yield event
        return

    state["mealContext"] = True
    parsed, question = read_constraints(message)
    active, cart = await commerce.tighten(identity.id, parsed)
    yield "cart", cart.model_dump()
    if question:
        state["unverifiedRestriction"] = (
            question + " To withdraw this request, say “clear unverified restriction”."
        )
        yield answer(history, state["unverifiedRestriction"])
        return
    if state.get("unverifiedRestriction"):
        yield answer(history, state["unverifiedRestriction"])
        return

    offline = (
        config.llm_provider != "gemini"
        or not config.gemini_api_key
        or not config.gemini_api_key.get_secret_value()
    )
    async with connect(token) as session:
        if payment or (identity.scope == "browser" and message.strip().casefold() == "preview"):
            if payment and pending_payment != cart.version:
                yield answer(history, "Review your current cart before choosing a payment method.")
                return
            body, trace, blocked = await call(
                session, "preview_order", {"paymentMethod": payment or "COD"}
            )
            yield "tool", trace
            if blocked:
                if body["code"] == "ADDRESS_REQUIRED":
                    yield "address_required", {"message": body["error"]}
                yield answer(history, body["error"])
                return
            if not payment:
                for prompt in request_payment(state, history, body):
                    yield prompt
                return
            state["approval"] = {
                key: body[key] for key in ("confirmationId", "cartVersion", "expiresAt")
            }
            yield "preview", visible(body)
            yield answer(history, preview_text(body))
            history[-1]["preview"] = True
            return
        if confirm or high:
            if pending_payment is not None:
                state["paymentPending"] = pending_payment
                yield answer(history, "Select a payment method before confirming this order.")
                return
            if (
                not approval
                or approval["cartVersion"] != cart.version
                or datetime.fromisoformat(approval["expiresAt"]) <= now()
                or high != ("challengeId" in approval)
            ):
                yield answer(
                    history,
                    "There is no current preview for that approval. Ask me to preview your cart again.",
                )
                return
            name = "confirm_high_value_order" if high else "place_order"
            args = {"confirmationId": approval["confirmationId"]}
            if high:
                args["challengeId"] = approval["challengeId"]
            body, trace, blocked = await call(session, name, args)
            yield "tool", trace
            if blocked:
                yield answer(history, body["error"])
            elif body.get("code") == "ADDITIONAL_CONFIRMATION":
                yield "warning", visible(body)
                state["approval"] = approval | {"challengeId": body["challengeId"]}
                yield answer(
                    history,
                    body["warning"]
                    + " Select the confirmation button or say “confirm high-value order”.",
                )
            else:
                state["lastOrder"] = body["orderId"]
                yield "order", body
                yield answer(
                    history,
                    f"Order placed for ₹{body['total']:,.2f}. Estimated delivery is {body['etaMinutes']} minutes.",
                )
            return

        async with Session() as db:
            profile, _ = commerce.policy(await commerce.owner(db, identity.id))
        if offline and re.fullmatch(
            r"(?:something nice|anything good|surprise me)[.!]?", message.strip(), re.I
        ):
            yield answer(history, "What kind of food are you in the mood for?")
            return
        if (
            offline
            and re.fullmatch(r"(?:make it two|add one more)[.!]?", message.strip(), re.I)
            and not cart.items
            and not state.get("candidates")
        ):
            yield answer(history, "Which dish would you like to add?")
            return
        if offline:
            async for event in local_checkout(
                identity, session, history, state, message, cart, profile
            ):
                yield event
            return
        state["browserCheckout"] = identity.scope == "browser"
        tools = (await session.list_tools()).tools
        available = {tool.name for tool in tools} - SERVER_APPROVAL
        if not permits_cart_tools(message):
            available -= ACTIONS
            if not re.search(r"\b(?:order|delivery|status|track|usual|history)\b", message, re.I):
                available &= {"search_restaurants", "get_menu", "view_cart"}
        if not re.search(
            r"\b(?:order|preview|checkout|buy|mangao|mangwana|review|get me|bring me|for two|for three|for four|for \d+)\b",
            message,
            re.I,
        ):
            available.discard("preview_order")
        if not re.search(r"\b(?:clear|empty|remove all)\b", message, re.I):
            available.discard("clear_cart")
        definitions = [
            types.FunctionDeclaration(
                name=tool.name,
                description=tool.description,
                parameters_json_schema=tool.inputSchema,
            )
            for tool in tools
            if tool.name in available
        ]
        context = {
            "city": profile.city,
            "diet": profile.diet,
            "excludedAllergens": profile.allergens,
            "defaultBudgetRupees": str(profile.budget) if profile.budget is not None else None,
            "activeConstraints": active.model_dump(),
            "cart": cart.model_dump(),
            "lastOrderId": state.get("lastOrder"),
            "recentCandidates": state.get("candidates"),
            "lastReferencedDish": state.get("lastReferencedDish"),
        }
        assert config.gemini_api_key is not None
        started = False
        async for event in model_reply(
            config.gemini_api_key.get_secret_value(),
            config.llm_model,
            history,
            state,
            message,
            session=session,
            definitions=definitions,
            context=context,
            prior_items=cart.items,
        ):
            if not started and event[0] == "error" and event[1].get("retryable"):
                # Never replay a request after Gemini has emitted text or called a tool.
                async for fallback in local_checkout(
                    identity, session, history, state, message, cart, profile
                ):
                    yield fallback
                return
            started = True
            yield event


async def local_checkout(
    identity: auth.Principal,
    session: ClientSession,
    history: list,
    state: dict,
    message: str,
    cart: Cart,
    profile: Profile,
) -> AsyncIterator[tuple[str, dict]]:
    async for event in local_reply(session, history, state, message, cart, profile):
        if identity.scope == "browser" and event[0] == "preview":
            for prompt in request_payment(state, history, event[1]):
                yield prompt
            return
        if event[0] == "tool" and event[1]["summary"].get("code") == "ADDRESS_REQUIRED":
            yield "address_required", {"message": event[1]["summary"]["error"]}
        yield event


async def model_reply(
    api_key: str,
    model: str,
    history: list,
    state: dict,
    message: str,
    *,
    session: ClientSession | None = None,
    definitions: list[types.FunctionDeclaration] | None = None,
    context: dict | None = None,
    prior_items: list | None = None,
) -> AsyncIterator[tuple[str, dict]]:
    system = PROMPT
    if context is not None:
        system += "\nCurrent server context:\n" + json.dumps(context)
    else:
        system += "\nThis is a general conversation turn. Shop tools are unavailable."
    messages = [
        types.Content(
            role="model" if entry["role"] == "assistant" else "user",
            parts=[types.Part.from_text(text=entry["content"])],
        )
        for entry in [item for item in history if not item.get("preview")][-18:]
    ]
    usage = {"inputTokens": 0, "outputTokens": 0}
    options = types.HttpOptions(
        timeout=12000,
        retry_options=types.HttpRetryOptions(attempts=1),
    )
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=definitions)] if definitions else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        max_output_tokens=2048,
        temperature=0.25 if definitions else 0.65,
        thinking_config=(
            types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
            if model.startswith("gemini-3")
            else types.ThinkingConfig(thinking_budget=256)
        ),
    )
    try:
        async with genai.Client(api_key=api_key, http_options=options).aio as client:
            async for event in model_loop(
                client,
                model,
                session,
                definitions or [],
                messages,
                history,
                state,
                message,
                prior_items or [],
                usage,
                config,
            ):
                yield event
    except errors.APIError as exc:
        if exc.code == 429:
            detail = "Gemini reached its rate or usage limit. Try again later or check your quota."
        elif exc.code in (401, 403) or "API_KEY_INVALID" in str(exc):
            detail = "Gemini rejected the API key. Check TWIGGY_GEMINI_API_KEY."
        elif exc.code in (502, 503, 504):
            detail = "Gemini is temporarily busy. Please try again in a moment."
        elif exc.code == 404:
            detail = "This Gemini model is unavailable. Check TWIGGY_LLM_MODEL."
        else:
            detail = "Gemini could not finish this request. Check your cart before retrying."
        yield "error", {"message": detail, "retryable": exc.code in (429, 500, 502, 503, 504)}
        return
    except (httpx.TransportError, TimeoutError):
        yield (
            "error",
            {
                "message": "Could not reach Gemini. Check your connection and try again.",
                "retryable": True,
            },
        )
        return
    yield "usage", usage


async def model_loop(
    client: AsyncClient,
    model: str,
    session: ClientSession | None,
    definitions: list[types.FunctionDeclaration],
    messages: list[types.Content],
    history: list,
    state: dict,
    message: str,
    prior_items: list,
    usage: dict,
    config: types.GenerateContentConfig,
) -> AsyncIterator[tuple[str, dict]]:
    available = {definition.name for definition in definitions}
    seen: set[tuple[str, str]] = set()
    cart_restaurant = prior_items[0].restaurantId if prior_items else None
    for _ in range(6):
        parts: list[types.Part] = []
        text = ""
        response = await client.models.generate_content_stream(
            model=model, contents=messages, config=config
        )
        counts = None
        async for chunk in response:
            if chunk.usage_metadata:
                counts = chunk.usage_metadata
            if not chunk.candidates or not chunk.candidates[0].content:
                continue
            for part in chunk.candidates[0].content.parts or []:
                # Retain Gemini's signed function parts for the next request.
                parts.append(part)
                if part.text and not part.thought:
                    text += part.text
                    yield "text", {"delta": part.text}
        if counts:
            usage["inputTokens"] += counts.prompt_token_count or 0
            usage["outputTokens"] += (counts.candidates_token_count or 0) + (
                counts.thoughts_token_count or 0
            )
        if text:
            history.append({"role": "assistant", "content": text})
        calls = [part.function_call for part in parts if part.function_call]
        if not calls:
            if not text:
                yield "error", {"message": "Gemini returned an empty response. Try rephrasing."}
            return
        messages.append(types.Content(role="model", parts=parts))
        results = []
        previewed = False
        for current in calls:
            name = current.name or ""
            args = current.args or {}
            raw = json.dumps(args)
            output: Any
            canonical = json.dumps(args, sort_keys=True)
            if (
                session is None
                or name not in available
                or not isinstance(args, dict)
                or previewed
                or len(raw) > 3000
            ):
                output = {"error": "This tool call is unavailable."}
            elif name in ACTIONS and (name, canonical) in seen:
                output = {"error": "This action already ran during this turn."}
            elif name == "cancel_order" and (
                not CANCEL.search(message) or NEGATION.search(message)
            ):
                output = {"error": "Ask for an explicit cancellation request."}
            elif (
                name == "replace_cart"
                and cart_restaurant
                and not re.fullmatch(
                    r"(?:yes[, ]+)?(?:switch restaurants|replace (?:my|the) (?:bag|cart))[.!]?",
                    message.strip(),
                    re.I,
                )
            ):
                output = {"error": "Ask for permission to replace the existing cart."}
            else:
                seen.add((name, canonical))
                output, trace, blocked = await call(session, name, args)
                yield "tool", trace
                if blocked and output.get("code") == "ADDRESS_REQUIRED":
                    yield "address_required", {"message": output["error"]}
                    yield answer(history, output["error"])
                    return
                if not blocked and isinstance(output, dict):
                    if name in {"search_restaurants", "get_menu"}:
                        state["candidates"] = output["dishes"][:8]
                        yield "dishes", {"dishes": output["dishes"][:8], "total": output["total"]}
                    if name in ACTIONS - {"preview_order", "cancel_order"}:
                        if args.get("dishId"):
                            state["lastReferencedDish"] = args["dishId"]
                        cart_restaurant = (
                            output["items"][0]["restaurantId"] if output["items"] else None
                        )
                        yield "cart", output
                    if name == "preview_order":
                        previewed = True
                        if state.get("browserCheckout"):
                            for prompt in request_payment(state, history, output):
                                yield prompt
                            return
                        yield "preview", visible(output)
                        state["approval"] = {
                            key: output[key]
                            for key in ("confirmationId", "cartVersion", "expiresAt")
                        }
                        preview = answer(history, preview_text(output))
                        history[-1]["preview"] = True
                        yield preview
            response_data = visible(output)
            if name in {"search_restaurants", "get_menu"} and "dishes" in response_data:
                response_data = {
                    "dishes": response_data["dishes"][:10],
                    "total": response_data["total"],
                }
            results.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        name=name, id=current.id, response={"result": response_data}
                    )
                )
            )
        messages.append(types.Content(role="user", parts=results))
        if previewed:
            return
    yield answer(
        history,
        "I reached my action limit for this reply. You can check your cart or ask me to continue.",
    )
