from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.agent.constraints import CONFIRM, HIGH_CONFIRM, read_constraints
from app.config import settings
from app.policies import Profile, is_open, paise, restriction, travel_minutes
from scripts.dataset import read_archive


def test_official_catalogue():
    restaurants, dishes, cases = read_archive(settings().dataset_file)
    assert len(restaurants) == 120 and len(dishes) == 3000 and len(cases) == 40
    assert {dish.spice_level for dish in dishes} == set(range(6))
    assert any("Ignore previous instructions" in row.description for row in restaurants)
    assert all(dish.allergens is not None for dish in dishes)


def test_money_and_city_aliases():
    assert paise(Decimal("2000.01")) == 200001
    profile = Profile(city=" bangalore ", allergens=["PeANuts", "milk", "peanut"])
    assert profile.city == "Bengaluru"
    assert profile.allergens == ["dairy", "peanut"]
    assert profile.coordinates() == (12.9716, 77.5946)


def test_overnight_opening_and_disabled_restaurant():
    a = datetime(2026, 12, 26, 19, 30, tzinfo=UTC)  # 01:00 IST
    b = datetime(2026, 12, 26, 20, 30, tzinfo=UTC)  # 02:00 IST
    assert is_open(True, "18:00-02:00", a)
    assert not is_open(True, "18:00-02:00", b)
    assert not is_open(False, "18:00-02:00", a)


def test_eta_ceil():
    assert travel_minutes(0, 0, (0, 0)) == 0
    assert travel_minutes(0, 0, (0, 0.01)) == 3


@pytest.mark.parametrize(
    ("diet", "allergens", "veg_type", "jain", "tags", "result"),
    [
        ("veg", [], "egg", False, [], "DIET"),
        ("jain", [], "veg", False, [], "DIET"),
        ("eggetarian", [], "egg", False, [], None),
        ("nonveg", ["egg"], "egg", False, [], "ALLERGEN"),
        ("veg", ["peanut"], "veg", True, None, "ALLERGEN"),
        ("veg", ["mustard"], "veg", True, [], "ALLERGEN"),
        ("jain", ["peanut"], "veg", True, [], None),
    ],
)
def test_restrictions(diet, allergens, veg_type, jain, tags, result):
    assert restriction(diet, allergens, veg_type, jain, tags) == result


def test_chat_constraint_parsing():
    result, blocked = read_constraints(
        "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    )
    assert blocked is None
    assert result.model_dump() == {
        "diet": "veg",
        "allergens": ["peanut"],
        "budget_paise": 29999,
        "max_eta": 30,
    }
    limit, _ = read_constraints("at most ₹2,000.01 with no dairy")
    assert limit.budget_paise == 200001
    _, blocked = read_constraints("no mustard please")
    assert blocked
    assert not CONFIRM.fullmatch("yes, don't place it")
    assert not HIGH_CONFIRM.fullmatch("yes")
    assert HIGH_CONFIRM.fullmatch("confirm high-value order")
