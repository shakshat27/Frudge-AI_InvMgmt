import json
from datetime import datetime, timedelta, timezone
from importlib import resources

import pytest

from frudge.foods import STAGES, all_foods, lookup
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
    f = lookup("Kimchi")
    assert (f.name, f.known, f.category) == ("kimchi", False, "other")
    assert f.shelf_life("fridge") == 3  # it could be leftovers


@pytest.mark.parametrize("name", ["milk", "chicken", "paneer", "tofu", "fish", "leftover rice"])
def test_fridge_food_on_the_counter_gets_two_hours(name):
    assert lookup(name).shelf_life("counter") * 24 == pytest.approx(2)


@pytest.mark.parametrize(
    "name", ["boiled eggs", "Eggs (boiled)", "sliced watermelon", "half avocado", "mashed potato", "coconut milk", "coconut chutney"]
)
def test_prepared_or_different_food_does_not_inherit_a_longer_life(name):
    f = lookup(name)
    assert not f.known and f.shelf_life("fridge") == 3


def test_spring_onions_are_not_onions():
    assert lookup("green onions").shelf_life("fridge") < lookup("red onions").shelf_life("fridge")


def test_names_in_other_scripts_stay_apart():
    names = [lookup(n).name for n in ("पनीर", "दूध", "Jalapeños")]
    assert names == ["पनीर", "दूध", "jalapeño"]


@pytest.mark.parametrize("name,key", [("2 cartons of milk", "milk"), ("3 bananas", "banana"), ("Sliced bread", "bread")])
def test_counts_and_containers_are_ignored(name, key):
    assert lookup(name).name == key


@pytest.mark.parametrize(
    "name,key",
    [("orange juice", "orange juice"), ("Red Bull", "red bull"), ("green beans", "green bean"), ("black beans", "black bean"),
     ("some fresh pasta", "pasta"), ("raw jackfruit", "raw jackfruit")],
)
def test_unknown_foods_keep_the_words_that_tell_them_apart(name, key):
    assert lookup(name).name == key and not lookup(name).known


@pytest.mark.parametrize(
    "name,key,fridge,counter",
    [
        ("Tomato Ketchup", "ketchup", 180, 30), ("ketchup bottle", "ketchup", 180, 30), ("Yellow mustard", "mustard", 365, 30),
        ("Mayo", "mayonnaise", 60, 2 / 24), ("strawberry jam", "jam", 180, 30), ("jar of peanut butter", "peanut butter", 60, 60),
        ("Pickles", "pickle", 30, 30), ("Mango Pickle", "pickle", 30, 30), ("Achaar", "pickle", 30, 30),
        ("dark soy sauce", "soy sauce", 30, 30), ("Sriracha", "chilli sauce", 180, 30), ("Red Chilli Sauce", "chilli sauce", 180, 30),
        ("honey", "honey", 365, 365), ("Desi Ghee", "ghee", 120, 90), ("olive oil", "cooking oil", 120, 90),
        ("black olives", "olive", 14, 14), ("tomato sauce", "pasta sauce", 4, 2 / 24), ("almonds", "nuts", 120, 60),
    ],
)
def test_packaged_food_uses_after_opening_times(name, key, fridge, counter):
    f = lookup(name)
    assert (f.name, f.known, f.shelf_life("fridge"), f.shelf_life("counter")) == (key, True, fridge, pytest.approx(counter))


@pytest.mark.parametrize(
    "packaged,fresh",
    [
        ("peanut butter", "butter"), ("ghee", "butter"), ("clarified butter", "butter"), ("chilli sauce", "green chilli"),
        ("green chilli sauce", "green chillies"), ("tomato ketchup", "tomato"), ("tomato sauce", "tomato"),
        ("strawberry jam", "strawberry"), ("mango pickle", "mango"), ("mango chutney", "mango"), ("lemon pickle", "lemon"),
        ("garlic pickle", "garlic"), ("cream cheese", "cheese"), ("condensed milk", "milk"), ("apple cider vinegar", "apple"),
        ("olive oil", "olives"), ("mustard oil", "mustard"), ("pickled cucumber", "cucumber"),
    ],
)
def test_packaged_food_is_not_its_lookalike(packaged, fresh):
    a, b = lookup(packaged), lookup(fresh)
    assert a.known and b.known and a.name != b.name


@pytest.mark.parametrize("name", ["chutney", "green chutney", "mint chutney", "pickled onions", "mustard greens", "ginger garlic paste"])
def test_fresh_or_unsourced_lookalikes_keep_the_short_default(name):
    assert not lookup(name).known and lookup(name).shelf_life("fridge") == 3


def test_every_name_and_alias_belongs_to_one_food():
    raw = json.loads(resources.files("frudge").joinpath("data/foods.json").read_text(encoding="utf-8"))
    names = [n for f in raw["foods"] for n in (f["name"], *f["aliases"])]
    assert len(names) == len(set(names))
    for f in raw["foods"]:
        assert {lookup(n).name for n in (f["name"], *f["aliases"])} == {f["name"]}


def test_no_ripeness_adds_days():
    assert all(f.stage_factor(s) <= 1 for f in all_foods() for s in STAGES)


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


def test_expired_twin_does_not_make_the_good_one_urgent():
    items = [item("banana", 3, -5, location="counter"), item("banana", 3, 6), item("milk", 1, 4)]
    top = next(r for r in suggest(items, NOW) if r["name"] == "Banana smoothie")
    assert top["uses_soon"] == []


def test_braces_in_the_shop_link_are_left_alone():
    assert shopping_list([], {"kiwi": 1}, NOW, "https://x/{id}?q={query}")[0]["url"] == "https://x/{id}?q=kiwi"


def test_shopping_links_can_be_turned_off():
    assert shopping_list([], {"bell pepper": 1}, NOW, "")[0]["url"] is None
