from collections import defaultdict
from datetime import datetime, timedelta
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.schemas import (
    Cart,
    CartItem,
    Challenge,
    DeliveryAddress,
    DishResult,
    Item,
    PaymentMethod,
    Placement,
    Preview,
    RestaurantResult,
    Search,
    SearchResult,
    TimelineEvent,
    Tracking,
)
from app.config import settings
from app.db import Session
from app.db.models import Confirmation, Dish, Order, OrderEvent, Restaurant, User
from app.policies import (
    Constraints,
    DomainError,
    Profile,
    allergen,
    city_name,
    is_open,
    now,
    paise,
    restriction,
    rupees,
    travel_minutes,
)

HIGH_VALUE = 200_000
CANCELLABLE = {"PLACED", "ACCEPTED"}
FLOW = {
    "PLACED": ("ACCEPTED", 15),
    "ACCEPTED": ("PREPARING", 45),
    "PREPARING": ("OUT_FOR_DELIVERY", 0),
    "OUT_FOR_DELIVERY": ("DELIVERED", 0),
}


def due_time(order: Order, at: datetime) -> datetime | None:
    if order.status not in FLOW:
        return None
    seconds = FLOW[order.status][1]
    if order.status == "PREPARING":
        seconds = order.snapshot["prepMinutes"] * 60
    if order.status == "OUT_FOR_DELIVERY":
        seconds = max(1, order.snapshot["etaMinutes"] - order.snapshot["prepMinutes"]) * 60
    return at + timedelta(seconds=seconds / settings().simulation_speed)


async def owner(session: AsyncSession, user_id: str, lock: bool = False) -> User:
    statement = select(User).where(User.id == user_id)
    user = await session.scalar(statement.with_for_update() if lock else statement)
    if user is None:
        raise DomainError("UNAUTHORIZED", "User is unavailable.", 401)
    return user


def policy(user: User) -> tuple[Profile, Constraints]:
    profile = Profile.model_validate(user.profile)
    active = Constraints(diet=profile.diet, allergens=profile.allergens).merge(
        Constraints.model_validate(user.constraints)
    )
    return profile, active


def travel(restaurant: Restaurant, profile: Profile) -> int:
    return travel_minutes(restaurant.lat, restaurant.lng, profile.coordinates())


def dish_result(dish: Dish, restaurant: Restaurant, profile: Profile, at: datetime) -> DishResult:
    return DishResult(
        dishId=dish.id,
        restaurantId=restaurant.id,
        name=dish.name,
        restaurantName=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        price=rupees(dish.price_paise),
        rating=dish.rating,
        restaurantRating=restaurant.rating,
        vegType=dish.veg_type,
        jainFriendly=dish.jain_friendly,
        spiceLevel=dish.spice_level,
        allergens=dish.allergens,
        etaMinutes=dish.prep_minutes + travel(restaurant, profile),
        available=is_open(restaurant.is_open, restaurant.open_hours, at),
    )


def matches(dish: Dish, result: DishResult, search: Search, constraints: Constraints) -> bool:
    words = (search.query or "").casefold().replace("-", " ").split()
    searchable = f"{result.name} {result.restaurantName} {result.cuisine}".casefold()
    if words and not all(word in searchable for word in words):
        return False
    if search.veg is False and dish.veg_type == "veg":
        return False
    if search.jain_friendly is False and dish.jain_friendly:
        return False
    if restriction(
        constraints.diet, constraints.allergens, dish.veg_type, dish.jain_friendly, dish.allergens
    ):
        return False
    limit = constraints.budget_paise
    if limit is not None and dish.price_paise > limit:
        return False
    if search.min_rating is not None and result.restaurantRating < search.min_rating:
        return False
    if constraints.max_eta is not None and result.etaMinutes > constraints.max_eta:
        return False
    if search.spice_level is not None and dish.spice_level != search.spice_level:
        return False
    if search.min_spice_level is not None and dish.spice_level < search.min_spice_level:
        return False
    if search.max_spice_level is not None and dish.spice_level > search.max_spice_level:
        return False
    if search.available is not None and result.available != search.available:
        return False
    return not search.open_now or result.available


async def search_catalog(
    user_id: str | None, filters: Search, restaurant_id: str | None = None
) -> SearchResult:
    async with Session() as session:
        if user_id is None:
            try:
                profile = Profile.model_validate({"city": filters.city or "Bengaluru"})
            except ValueError as exc:
                raise DomainError("CITY", "Choose a supported delivery city.") from exc
            active = Constraints()
        else:
            profile, active = policy(await owner(session, user_id))
        try:
            city = city_name(filters.city) if filters.city else profile.city
        except ValueError as exc:
            raise DomainError("CITY", str(exc)) from exc
        if city != profile.city:
            raise DomainError("CITY", "Change your delivery city to browse there.")
        if restaurant_id:
            restaurant = await session.get(Restaurant, restaurant_id)
            if restaurant is None or restaurant.city != city:
                raise DomainError("RESTAURANT_NOT_FOUND", "Restaurant is unavailable here.", 404)
        rules = active.merge(
            Constraints(
                diet=filters.diet or "nonveg",
                allergens=[allergen(value) for value in filters.exclude_allergens],
                budget_paise=paise(filters.max_price) if filters.max_price is not None else None,
                max_eta=filters.max_eta_minutes,
            )
        )
        if filters.veg or filters.jain_friendly:
            rules = rules.merge(Constraints(diet="jain" if filters.jain_friendly else "veg"))

        statement = select(Dish, Restaurant).join(Restaurant).where(Restaurant.city == city)
        if restaurant_id:
            statement = statement.where(Restaurant.id == restaurant_id)
        if filters.cuisine:
            statement = statement.where(
                Restaurant.cuisine.ilike(filters.cuisine.replace("%", "").replace("_", ""))
            )
        at = now()
        found = []
        for dish, restaurant in (await session.execute(statement)).all():
            result = dish_result(dish, restaurant, profile, at)
            if matches(dish, result, filters, rules):
                found.append(result)

    if filters.sort == "price":
        found.sort(key=lambda row: (row.price, -row.rating, row.dishId))
    elif filters.sort == "eta":
        found.sort(key=lambda row: (row.etaMinutes, -row.rating, row.dishId))
    else:
        found.sort(key=lambda row: (-row.rating, -row.restaurantRating, row.dishId))
    if filters.grouped:
        # One representative dish per restaurant, selected from the matching dishes.
        representatives: dict[str, DishResult] = {}
        for item in found:
            representatives.setdefault(item.restaurantId, item)
        found = list(representatives.values())
        if filters.sort == "rating":
            found.sort(key=lambda item: (-item.restaurantRating, -item.rating, item.restaurantId))
    start = (filters.page - 1) * filters.page_size
    page = found[start : start + filters.page_size]
    grouped = defaultdict(list)
    for row in page:
        grouped[row.restaurantId].append(row)
    return SearchResult(
        dishes=page,
        restaurants=[
            RestaurantResult(
                restaurantId=rows[0].restaurantId,
                name=rows[0].restaurantName,
                city=rows[0].city,
                cuisine=rows[0].cuisine,
                rating=rows[0].restaurantRating,
                available=rows[0].available,
                dishes=rows,
            )
            for rows in grouped.values()
        ],
        page=filters.page,
        pageSize=filters.page_size,
        total=len(found),
    )


async def cart_snapshot(
    session: AsyncSession, user: User, amounts: dict[str, int]
) -> tuple[Cart, dict]:
    profile, active = policy(user)
    at = now()
    rows = (
        (
            await session.execute(
                select(Dish, Restaurant).join(Restaurant).where(Dish.id.in_(amounts))
            )
        ).all()
        if amounts
        else []
    )
    total = 0
    prep = 0
    transit = 0
    warnings = []
    items = []
    for dish, restaurant in sorted(rows, key=lambda row: row[0].id):
        result = dish_result(dish, restaurant, profile, at)
        quantity = amounts[dish.id]
        line = dish.price_paise * quantity
        total += line
        if restaurant.city != profile.city:
            warnings.append(f"CITY: {dish.name} is outside your delivery city.")
        if not result.available:
            warnings.append(f"CLOSED: {restaurant.name} is closed.")
        prohibited = restriction(
            active.diet, active.allergens, dish.veg_type, dish.jain_friendly, dish.allergens
        )
        if prohibited:
            warnings.append(f"{prohibited}: {dish.name} does not meet your preferences.")
        prep = max(prep, dish.prep_minutes)
        transit = max(transit, result.etaMinutes - dish.prep_minutes)
        items.append(CartItem(**result.model_dump(), quantity=quantity, lineTotal=rupees(line)))

    if len(rows) != len(amounts):
        warnings.append("DISH_NOT_FOUND: Some cart items no longer exist.")
    if len({item.restaurantId for item in items}) > 1:
        warnings.append("RESTAURANT_SWITCH: Confirm a replacement to switch restaurants.")
    if active.budget_paise is not None and total > active.budget_paise:
        warnings.append(f"BUDGET: Payable amount exceeds ₹{rupees(active.budget_paise):.2f}.")
    if active.max_eta is not None and items and prep + transit > active.max_eta:
        warnings.append(f"ETA: Estimated delivery exceeds {active.max_eta} minutes.")
    cart = Cart(
        version=user.version,
        items=items,
        subtotal=rupees(total),
        fees=0,
        total=rupees(total),
        etaMinutes=prep + transit if items else None,
        warnings=list(dict.fromkeys(warnings)),
        checkoutEligible=bool(items) and not warnings,
        deliveryIssue=profile.delivery_issue() if user.email else None,
        spendingLimit=rupees(active.budget_paise) if active.budget_paise is not None else None,
    )
    snapshot = {
        "items": [item.model_dump() for item in items],
        "subtotal": cart.subtotal,
        "fees": cart.fees,
        "total": cart.total,
        "totalPaise": total,
        "etaMinutes": cart.etaMinutes,
        "prepMinutes": prep,
        "deliveryAddress": (
            f"{profile.address}, {profile.city} {profile.pin}"
            if profile.pin and profile.address
            else profile.address or f"Central {profile.city}"
        ),
        "coordinates": list(profile.coordinates()),
        "city": profile.city,
        "policy": active.model_dump(),
    }
    return cart, snapshot


async def view_cart(user_id: str) -> Cart:
    async with Session() as session:
        user = await owner(session, user_id)
        cart, _ = await cart_snapshot(session, user, user.cart)
        return cart


def reject_cart(cart: Cart) -> None:
    if cart.warnings:
        first, _, _ = cart.warnings[0].partition(":")
        raise DomainError(first, " ".join(cart.warnings), 409)


async def edit_cart(
    user_id: str,
    action: str,
    dish_id: str = "",
    quantity: int = 1,
    replacement: str = "",
    items: list[Item] | None = None,
) -> Cart:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        amounts = dict(user.cart)
        if action in {"add", "set", "decrement", "swap"} and not 1 <= quantity <= 50:
            raise DomainError("QUANTITY", "Quantity must be between 1 and 50.")
        if action == "add":
            amounts[dish_id] = amounts.get(dish_id, 0) + quantity
        elif action == "set":
            if dish_id not in amounts:
                raise DomainError("NOT_IN_CART", "That dish is not in the cart.", 404)
            amounts[dish_id] = quantity
        elif action == "decrement":
            if dish_id not in amounts:
                raise DomainError("NOT_IN_CART", "That dish is not in the cart.", 404)
            left = amounts[dish_id] - quantity
            if left > 0:
                amounts[dish_id] = left
            else:
                del amounts[dish_id]
        elif action == "remove":
            amounts.pop(dish_id, None)
        elif action == "clear":
            amounts.clear()
        elif action == "swap":
            old = amounts.pop(dish_id, None)
            if old is None:
                raise DomainError("NOT_IN_CART", "The dish to replace is not in the cart.", 404)
            previous = await session.get(Dish, dish_id)
            proposed_dish = await session.get(Dish, replacement)
            if previous and proposed_dish and previous.restaurant_id != proposed_dish.restaurant_id:
                raise DomainError(
                    "RESTAURANT_SWITCH", "Confirm a cart replacement to switch restaurants.", 409
                )
            amounts[replacement] = amounts.get(replacement, 0) + old
        elif action == "replace":
            proposed = items or []
            amounts = {item.dish_id: item.quantity for item in proposed}
            if len(amounts) != len(proposed):
                raise DomainError("DUPLICATE_ITEM", "List each dish once.")
        else:
            raise DomainError("ACTION", "Unknown cart action.")
        if len(amounts) > 30 or any(amount > 50 for amount in amounts.values()):
            raise DomainError("QUANTITY", "A cart can hold 30 distinct dishes and 50 of each.")
        cart, _ = await cart_snapshot(session, user, amounts)
        reducing = action in {"decrement", "remove", "clear"} or (
            action == "set" and quantity < user.cart.get(dish_id, 0)
        )
        if not reducing:
            reject_cart(cart)
        if action == "clear" or (user.cart and not amounts):
            user.constraints = {**user.constraints, "budget_paise": None, "max_eta": None}
            cart.spendingLimit = None
            cart.warnings = []
        if amounts != user.cart or action == "clear":
            user.cart = amounts
            user.version += 1
        return cart.model_copy(update={"version": user.version})


async def update_profile(user_id: str, profile: Profile) -> Cart:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        old = Profile.model_validate(user.profile)
        if old.city != profile.city:
            if profile.address == old.address:
                profile.address = ""
                profile.pin = ""
            if (profile.lat, profile.lng) == (old.lat, old.lng):
                profile.lat = profile.lng = None
        if profile.address and profile.pin and (issue := profile.delivery_issue()):
            raise DomainError("ADDRESS_INVALID", issue, 422)
        user.profile = profile.model_dump(mode="json")
        user.version += 1
        cart, _ = await cart_snapshot(session, user, user.cart)
        return cart


async def save_delivery(user_id: str, delivery: DeliveryAddress) -> Cart:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        profile = Profile.model_validate(user.profile)
        if delivery.city != profile.city:
            raise DomainError("CITY", "Your city changed. Check your delivery address again.", 409)
        profile.address = delivery.address.strip()
        profile.pin = delivery.pin
        if issue := profile.delivery_issue():
            raise DomainError("ADDRESS_INVALID", issue, 422)
        user.profile = profile.model_dump(mode="json")
        user.version += 1
        cart, _ = await cart_snapshot(session, user, user.cart)
        return cart


async def clear_budget(user_id: str) -> Cart:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        if user.constraints.get("budget_paise") is not None:
            user.constraints = {**user.constraints, "budget_paise": None}
            user.version += 1
        cart, _ = await cart_snapshot(session, user, user.cart)
        return cart


async def tighten(user_id: str, extra: Constraints) -> tuple[Constraints, Cart]:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        previous = Constraints.model_validate(user.constraints)
        active = previous.merge(extra)
        if extra.budget_paise is not None:
            active.budget_paise = extra.budget_paise
        if active != previous:
            user.constraints = active.model_dump()
            user.version += 1
        cart, _ = await cart_snapshot(session, user, user.cart)
        return active, cart


async def preview(user_id: str, payment: PaymentMethod = "COD") -> Preview:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        cart, snapshot = await cart_snapshot(session, user, user.cart)
        reject_cart(cart)
        if not cart.items or cart.etaMinutes is None:
            raise DomainError("EMPTY_CART", "Add a dish before checkout.", 409)
        if cart.deliveryIssue:
            raise DomainError("ADDRESS_REQUIRED", cart.deliveryIssue, 409)
        snapshot["paymentMethod"] = payment
        confirmation_id = token_urlsafe(32)
        expires = now() + timedelta(minutes=5)
        session.add(
            Confirmation(
                id=confirmation_id,
                user_id=user.id,
                version=user.version,
                snapshot=snapshot,
                expires=expires,
            )
        )
        return Preview(
            confirmationId=confirmation_id,
            expiresAt=expires.isoformat(),
            cartVersion=user.version,
            items=cart.items,
            subtotal=cart.subtotal,
            fees=cart.fees,
            total=cart.total,
            etaMinutes=cart.etaMinutes,
            deliveryAddress=snapshot["deliveryAddress"],
            paymentMethod=payment,
            requiresAdditionalConfirmation=snapshot["totalPaise"] > HIGH_VALUE,
        )


async def place(
    user_id: str, confirmation_id: str, challenge_id: str | None = None
) -> Placement | Challenge:
    async with Session.begin() as session:
        user = await owner(session, user_id, lock=True)
        confirmation = await session.scalar(
            select(Confirmation)
            .where(Confirmation.id == confirmation_id, Confirmation.user_id == user_id)
            .with_for_update()
        )
        if confirmation is None:
            raise DomainError("CONFIRMATION_INVALID", "Preview and approve this order first.", 404)
        if confirmation.stage == "used" or confirmation.expires <= now():
            raise DomainError("CONFIRMATION_INVALID", "This confirmation expired or was used.", 409)
        if user.version != confirmation.version:
            raise DomainError(
                "CONFIRMATION_STALE", "Your cart or preferences changed. Preview again.", 409
            )
        cart, snapshot = await cart_snapshot(session, user, user.cart)
        reject_cart(cart)
        if cart.deliveryIssue:
            raise DomainError("ADDRESS_REQUIRED", cart.deliveryIssue, 409)
        snapshot["paymentMethod"] = confirmation.snapshot.get("paymentMethod", "COD")
        if not cart.items or snapshot != confirmation.snapshot:
            raise DomainError("CONFIRMATION_STALE", "The order changed. Preview it again.", 409)
        if snapshot["totalPaise"] > HIGH_VALUE:
            if confirmation.stage == "preview" and challenge_id is None:
                confirmation.stage = "warning"
                confirmation.challenge = token_urlsafe(32)
                return Challenge(
                    challengeId=confirmation.challenge,
                    total=cart.total,
                    warning=f"Confirm again to place this ₹{cart.total:,.2f} order.",
                )
            if (
                confirmation.stage != "warning"
                or not challenge_id
                or challenge_id != confirmation.challenge
            ):
                raise DomainError(
                    "SECOND_APPROVAL_REQUIRED", "A fresh approval of the warning is required.", 409
                )
        elif challenge_id is not None:
            raise DomainError(
                "CHALLENGE_UNEXPECTED", "This order requires a standard confirmation."
            )
        at = now()
        order = Order(
            id=str(uuid4()), user_id=user.id, snapshot=snapshot, status="PLACED", created=at
        )
        order.due = due_time(order, at)
        session.add(order)
        await session.flush()
        session.add(OrderEvent(order_id=order.id, user_id=user.id, status=order.status, at=at))
        confirmation.stage = "used"
        user.cart = {}
        user.constraints = {**user.constraints, "budget_paise": None, "max_eta": None}
        user.version += 1
        return placement(order)


def placement(order: Order) -> Placement:
    return Placement(
        orderId=order.id,
        total=order.snapshot["total"],
        etaMinutes=order.snapshot["etaMinutes"],
        status=order.status,
    )


def event_model(event: OrderEvent) -> TimelineEvent:
    return TimelineEvent(
        id=event.id, status=event.status, at=event.at.isoformat(), reason=event.reason
    )


async def owned_order(
    session: AsyncSession, user_id: str, order_id: str, lock: bool = False
) -> Order:
    statement = select(Order).where(Order.user_id == user_id, Order.id == order_id)
    order = await session.scalar(statement.with_for_update() if lock else statement)
    if order is None:
        raise DomainError("ORDER_NOT_FOUND", "Order was not found.", 404)
    return order


async def track(user_id: str, order_id: str) -> Tracking:
    async with Session() as session:
        order = await owned_order(session, user_id, order_id, lock=True)
        events = await session.scalars(
            select(OrderEvent)
            .where(OrderEvent.order_id == order_id, OrderEvent.user_id == user_id)
            .order_by(OrderEvent.id)
        )
        return Tracking(
            **placement(order).model_dump(),
            timeline=[event_model(event) for event in events],
            cancellationEligible=order.status in CANCELLABLE,
            items=order.snapshot["items"],
            deliveryAddress=order.snapshot["deliveryAddress"],
            paymentMethod=order.snapshot.get("paymentMethod", "COD"),
        )


async def cancel(user_id: str, order_id: str, reason: str | None = None) -> Placement:
    async with Session.begin() as session:
        order = await owned_order(session, user_id, order_id, lock=True)
        if order.status not in CANCELLABLE:
            raise DomainError(
                "CANNOT_CANCEL", "Order can only be cancelled before preparation.", 409
            )
        order.status = "CANCELLED"
        order.due = None
        session.add(
            OrderEvent(
                order_id=order.id, user_id=user_id, status=order.status, at=now(), reason=reason
            )
        )
        return placement(order)


async def history(user_id: str) -> list[Placement]:
    async with Session() as session:
        rows = await session.scalars(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created.desc(), Order.id)
            .limit(50)
        )
        return [placement(order) for order in rows]


async def usual(user_id: str) -> list[CartItem]:
    async with Session() as session:
        user = await owner(session, user_id)
        query = select(Order).where(Order.user_id == user_id, Order.status == "DELIVERED")
        if user.memory_since:
            query = query.where(Order.created >= user.memory_since)
        order = await session.scalar(query.order_by(Order.created.desc()).limit(1))
        if order is None:
            return []
        amounts = {item["dishId"]: item["quantity"] for item in order.snapshot["items"]}
        cart, _ = await cart_snapshot(session, user, amounts)
        return cart.items if cart.checkoutEligible else []
