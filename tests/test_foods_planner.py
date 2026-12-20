from datetime import datetime, timedelta, timezone

import pytest

from frudge.foods import lookup
from frudge.planner import shopping_list, suggest, use_soon
from frudge.reconcile import Item

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "name,key",
    [("Bananas", "banana"), ("tomatoes", "tomato"), ("Cheese Slices", "cheese"), ("capsicum", "bell pepper"),
     ("some fresh coriander", "coriander"), ("big red apples", "apple"), ("mangoes", "mango"), ("Dahi", "yogurt"),
     ("strawberries", "strawberry"), ("green chillies", "green chilli")],
)
def test_lookup(name, key):
    assert lookup(name).name == key


def test_unknown_food_keeps_its_name_with_default_life():
    f = lookup("Hummus")
    assert (f.name, f.known, f.category) == ("hummus", False, "other")
    assert f.shelf_life("fridge") == 7


def test_food_not_kept_in_a_place_falls_back():
    assert lookup("milk").shelf_life("counter") == lookup("milk").shelf_life("fridge")


def item(key, qty, days, location="fridge", status="active"):
    return Item(key, location, status, qty, NOW, NOW, NOW + timedelta(days=days), category="x")


def test_use_soon_orders_by_expiry_and_skips_fresh_and_gone():
    items = [item("banana", 3, 1.5), item("spinach", 1, 0.5), item("egg", 6, 20), item("milk", 0, 1, status="gone")]
    assert [i.key for i in use_soon(items, NOW)] == ["spinach", "banana"]


def test_recipes_prefer_the_food_that_expires_first():
    items = [item("banana", 3, 1), item("milk", 1, 4), item("egg", 6, 20), item("tomato", 4, 6), item("onion", 3, 25)]
    top = suggest(items, NOW)
    assert top[0]["name"] == "Banana smoothie"
    assert "banana" in top[0]["uses_soon"]
    assert all(len(r["missing"]) <= 1 for r in top)


def test_expired_food_is_not_suggested():
    items = [item("banana", 3, -1), item("milk", 1, 4)]
    assert all("banana" not in r["uses"] for r in suggest(items, NOW))


def test_shopping_list_counts_expired_stock_as_missing():
    items = [item("milk", 1, -1), item("egg", 4, 10), item("banana", 5, 3)]
    out = {s["key"]: s for s in shopping_list(items, {"milk": 1, "egg": 6, "banana": 4, "bread": 1}, NOW, "https://shop.example/s?q={query}")}
    assert out["milk"]["reason"] == "expired"
    assert out["egg"]["buy"] == 2
    assert out["bread"]["reason"] == "out of stock"
    assert out["bread"]["url"] == "https://shop.example/s?q=bread"
    assert "banana" not in out


def test_shopping_links_can_be_turned_off():
    assert shopping_list([], {"bell pepper": 1}, NOW, "")[0]["url"] is None
