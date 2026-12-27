import math
import re
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
Money = Decimal
CITIES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
# Approximate delivery areas for the simulator.
PIN_PREFIXES = {
    "Bengaluru": ("560",),
    "Mumbai": ("400",),
    "Delhi": ("110",),
    "Hyderabad": ("500",),
    "Chennai": ("600",),
    "Pune": ("411",),
}
CITY_ALIASES = {city.lower(): city for city in CITIES} | {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
}
DIET_RANK = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
ALLERGEN_VARIANTS = {
    "peanut": ("peanuts", "groundnut", "groundnuts"),
    "tree_nut": ("tree nuts", "tree nut", "tree_nuts", "cashew", "cashews", "almonds", "walnuts"),
    "dairy": ("milk", "lactose"),
    "gluten": ("wheat",),
    "egg": ("eggs",),
    "soy": ("soya", "soybean", "soybeans"),
    "shellfish": ("prawn", "prawns", "shrimp", "crab"),
    "fish": ("fishes",),
    "sesame": ("til",),
}
ALLERGEN_ALIASES = {
    word: name for name, aliases in ALLERGEN_VARIANTS.items() for word in (name, *aliases)
}
IST = ZoneInfo("Asia/Kolkata")


def now() -> datetime:
    return datetime.now(UTC)


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def city_name(value: str) -> str:
    city = CITY_ALIASES.get(value.strip().casefold())
    if not city:
        raise ValueError("Choose one of the six service cities.")
    return city


def allergen(value: str) -> str:
    name = value.strip().casefold().replace("-", "_")
    return ALLERGEN_ALIASES.get(name, name.replace(" ", "_"))


def paise(value: Decimal | float | str) -> int:
    return int(Decimal(str(value)) * 100)


def rupees(value: int) -> float:
    return value / 100


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: Diet = "nonveg"
    allergens: list[str] = Field(default_factory=list, max_length=30)
    city: str = "Bengaluru"
    budget: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=2)
    address: str = Field("", max_length=240)
    pin: str = Field("", pattern=r"^(?:[1-9][0-9]{5})?$")
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @field_validator("address", "pin")
    @classmethod
    def trim_delivery_fields(cls, value: str) -> str:
        return value.strip()

    @field_validator("city")
    @classmethod
    def validate_city(cls, value: str) -> str:
        return city_name(value)

    @field_validator("allergens")
    @classmethod
    def validate_allergens(cls, values: list[str]) -> list[str]:
        normalized = {allergen(value) for value in values}
        if any(not re.fullmatch(r"[a-z0-9_]{1,40}", value) for value in normalized):
            raise ValueError("Enter short allergen names.")
        return sorted(normalized)

    @model_validator(mode="after")
    def validate_coordinates(self) -> "Profile":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both latitude and longitude.")
        return self

    def delivery_issue(self) -> str | None:
        if len(self.address) < 5 or not self.pin:
            return f"Enter your street address and six-digit PIN for {self.city}."
        if not self.pin.startswith(PIN_PREFIXES[self.city]):
            return f"Enter a PIN in {self.city}'s delivery area."
        for name, city in CITY_ALIASES.items():
            if city != self.city and re.search(rf"\b{re.escape(name)}\b", self.address, re.I):
                return f"Your address mentions another city. Enter an address in {self.city}."
        if distance_km(*self.coordinates(), CITIES[self.city]) > 30:
            return f"Your coordinates are outside the {self.city} delivery area. Update them in Profile."
        return None

    def coordinates(self) -> tuple[float, float]:
        if self.lat is not None and self.lng is not None:
            return self.lat, self.lng
        return CITIES[self.city]


class Constraints(BaseModel):
    diet: Diet = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    budget_paise: int | None = None
    max_eta: int | None = None

    def merge(self, new: "Constraints") -> "Constraints":
        budgets = [value for value in (self.budget_paise, new.budget_paise) if value is not None]
        times = [value for value in (self.max_eta, new.max_eta) if value is not None]
        return Constraints(
            diet=max((self.diet, new.diet), key=DIET_RANK.__getitem__),
            allergens=sorted(set(self.allergens) | set(new.allergens)),
            budget_paise=min(budgets, default=None),
            max_eta=min(times, default=None),
        )


def restriction(
    diet: Diet, allergens: list[str], veg_type: str, jain: bool, contents: list[str] | None
) -> str | None:
    if (
        veg_type not in {"veg", "egg", "nonveg"}
        or (diet in {"veg", "jain"} and veg_type != "veg")
        or (diet == "eggetarian" and veg_type == "nonveg")
        or (diet == "jain" and not jain)
    ):
        return "DIET"
    ingredient_tags = set(contents or [])
    if veg_type == "egg":
        ingredient_tags.add("egg")
    unknown = set(allergens) - set(ALLERGEN_VARIANTS)
    if allergens and (contents is None or unknown or ingredient_tags.intersection(allergens)):
        return "ALLERGEN"
    return None


def is_open(flag: bool, hours: str, at: datetime) -> bool:
    start, end = (time.fromisoformat(value) for value in hours.split("-"))
    local = at.astimezone(IST).time()
    return flag and (start <= local < end if start < end else local >= start or local < end)


def distance_km(lat: float, lng: float, destination: tuple[float, float]) -> float:
    lat_a, lat_b = map(math.radians, (lat, destination[0]))
    delta_lng = math.radians(destination[1] - lng)
    a = math.sin((lat_b - lat_a) / 2) ** 2
    a += math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lng / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(min(1, a)))


def travel_minutes(lat: float, lng: float, destination: tuple[float, float]) -> int:
    return math.ceil(distance_km(lat, lng, destination) * 60 / 24)
