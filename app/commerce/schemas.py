from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictInt

from app.policies import Diet


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Search(Input):
    query: str | None = Field(None, max_length=120)
    city: str | None = None
    cuisine: str | None = None
    diet: Diet | None = None
    veg: bool | None = None
    jain_friendly: bool | None = Field(None, alias="jainFriendly")
    max_price: Decimal | None = Field(None, alias="maxPrice", ge=0, decimal_places=2)
    min_rating: float | None = Field(None, alias="minRating", ge=0, le=5)
    max_eta_minutes: int | None = Field(None, alias="maxEtaMinutes", ge=0)
    spice_level: int | None = Field(None, alias="spiceLevel", ge=0, le=5)
    min_spice_level: int | None = Field(None, alias="minSpiceLevel", ge=0, le=5)
    max_spice_level: int | None = Field(None, alias="maxSpiceLevel", ge=0, le=5)
    exclude_allergens: list[str] = Field(default_factory=list, alias="excludeAllergens")
    open_now: bool = Field(True, alias="openNow")
    available: bool | None = None
    grouped: bool = False
    page: int = Field(1, ge=1, le=3000)
    page_size: int = Field(12, alias="pageSize", ge=1, le=50)
    sort: Literal["rating", "price", "eta"] = "rating"


class DishResult(BaseModel):
    dishId: str
    restaurantId: str
    name: str
    restaurantName: str
    city: str
    cuisine: str
    price: float
    rating: float
    restaurantRating: float
    vegType: str
    jainFriendly: bool
    spiceLevel: int
    allergens: list[str] | None
    etaMinutes: int
    available: bool


class RestaurantResult(BaseModel):
    restaurantId: str
    name: str
    city: str
    cuisine: str
    rating: float
    available: bool
    dishes: list[DishResult]


class SearchResult(BaseModel):
    dishes: list[DishResult]
    restaurants: list[RestaurantResult]
    page: int
    pageSize: int
    total: int


class Item(Input):
    dish_id: str = Field(alias="dishId", min_length=1, max_length=12)
    quantity: StrictInt = Field(1, ge=1, le=50)


class Items(Input):
    items: list[Item] = Field(max_length=30)


class CartItem(DishResult):
    quantity: int
    lineTotal: float


PaymentMethod = Literal["COD", "UPI", "CARD"]


class Payment(Input):
    paymentMethod: PaymentMethod


class DeliveryAddress(Input):
    city: str
    address: str = Field(min_length=5, max_length=240)
    pin: str = Field(pattern=r"^[1-9][0-9]{5}$")


class Cart(BaseModel):
    version: int
    items: list[CartItem]
    subtotal: float
    fees: float
    total: float
    etaMinutes: int | None
    warnings: list[str]
    checkoutEligible: bool
    deliveryIssue: str | None = None
    spendingLimit: float | None = None


class Preview(BaseModel):
    confirmationId: str
    expiresAt: str
    cartVersion: int
    items: list[CartItem]
    subtotal: float
    fees: float
    total: float
    etaMinutes: int
    deliveryAddress: str
    paymentMethod: PaymentMethod = "COD"
    requiresAdditionalConfirmation: bool


class Placement(BaseModel):
    orderId: str
    total: float
    etaMinutes: int
    status: str


class Challenge(BaseModel):
    code: Literal["ADDITIONAL_CONFIRMATION"] = "ADDITIONAL_CONFIRMATION"
    challengeId: str
    total: float
    warning: str


class CheckoutResult(RootModel[Placement | Challenge]):
    pass


class TimelineEvent(BaseModel):
    id: int
    status: str
    at: str
    reason: str | None


class Tracking(Placement):
    timeline: list[TimelineEvent]
    cancellationEligible: bool
    items: list[CartItem]
    deliveryAddress: str
    paymentMethod: PaymentMethod = "COD"
