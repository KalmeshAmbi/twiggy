import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.policies import CITIES, allergen, is_open, now

URL = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
PREFIX = "twiggy_genie_v1/"
FILES = {
    "README.md",
    "restaurants.csv",
    "restaurants.json",
    "dishes.csv",
    "dishes.json",
    "intents.json",
}


class RestaurantRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^R[0-9]{3}$")
    name: str
    city: str
    cuisine: str
    description: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    rating: float = Field(ge=0, le=5)
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class DishRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^D[0-9]{4}$")
    restaurant_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(gt=0)
    prep_minutes: int = Field(gt=0)
    rating: float = Field(ge=0, le=5)


def read_archive(path: Path) -> tuple[list[RestaurantRow], list[DishRow], list[dict]]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("Official dataset SHA-256 mismatch.")
    with ZipFile(io.BytesIO(raw)) as archive:
        if sorted(archive.namelist()) != sorted(PREFIX + name for name in FILES):
            raise ValueError("Unexpected ZIP entries.")
        if sum(entry.file_size for entry in archive.infolist()) > 8_000_000:
            raise ValueError("Dataset exceeds extraction limit.")

        def read(name: str) -> str:
            return archive.read(PREFIX + name).decode("utf-8-sig")

        restaurants = TypeAdapter(list[RestaurantRow]).validate_json(read("restaurants.json"))
        dishes = TypeAdapter(list[DishRow]).validate_json(read("dishes.json"))
        restaurant_csv = [
            RestaurantRow.model_validate(row)
            for row in csv.DictReader(io.StringIO(read("restaurants.csv")))
        ]
        dish_csv = [
            DishRow.model_validate(
                row | {"allergens": row["allergens"].split(";") if row["allergens"] else []}
            )
            for row in csv.DictReader(io.StringIO(read("dishes.csv")))
        ]
        if restaurants != restaurant_csv or dishes != dish_csv:
            raise ValueError("CSV and JSON catalogue records differ.")
        intents = json.loads(read("intents.json"))
        read("README.md")

    restaurant_ids = {row.id for row in restaurants}
    dish_ids = {row.id for row in dishes}
    if (
        len(restaurants) != 120
        or len(restaurant_ids) != 120
        or len(dishes) != 3000
        or len(dish_ids) != 3000
    ):
        raise ValueError("Unexpected row counts or duplicate catalogue IDs.")
    if {row.city for row in restaurants} != set(CITIES):
        raise ValueError("Unexpected service cities.")
    if any(row.restaurant_id not in restaurant_ids for row in dishes):
        raise ValueError("A dish references an unknown restaurant.")
    if len(intents) != 40 or {case["id"] for case in intents} != set(range(1, 41)):
        raise ValueError("Expected 40 uniquely identified official intents.")
    for restaurant in restaurants:
        is_open(restaurant.is_open, restaurant.open_hours, now())
    for dish in dishes:
        dish.allergens = sorted({allergen(value) for value in dish.allergens})
    return restaurants, dishes, intents
