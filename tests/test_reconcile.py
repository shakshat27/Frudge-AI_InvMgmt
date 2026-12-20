from datetime import datetime, timedelta, timezone

from frudge.foods import lookup
from frudge.reconcile import reconcile
from frudge.vision import Detection

T0 = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)


def D(name, q, conf=0.9, stage="unknown", days=None):
    return Detection(name=name, quantity=q, confidence=conf, stage=stage, days_left=days)


def run(scans, location="fridge"):
    items, all_events = [], []
    for n, dets in enumerate(scans):
        items, events = reconcile(items, dets, location, T0 + timedelta(hours=12 * n))
        all_events.append(events)
    return {i.key: i for i in items}, all_events


def test_name_variants_merge_into_one_item():
    items, events = run([[D("bananas", 3), D("Banana (ripe)", 2)]])
    assert list(items) == ["banana"]
    assert items["banana"].quantity == 5
    assert [e.kind for e in events[0]] == ["added"]


def test_low_confidence_item_waits_for_a_second_sighting():
    items, events = run([[D("milk", 1), D("lemon", 1, conf=0.4)]])
    assert items["lemon"].status == "pending" and events[0][0].key == "milk"
    items, _ = run([[D("milk", 1), D("lemon", 1, conf=0.4)], [D("milk", 1), D("lemon", 1, conf=0.5)]])
    assert items["lemon"].status == "active"


def test_one_off_phantom_is_dropped_silently():
    items, events = run([[D("milk", 1), D("lemon", 1, conf=0.4)], [D("milk", 1)]])
    assert "lemon" not in items
    assert all(e.key != "lemon" for evs in events for e in evs)


def test_one_missed_scan_does_not_remove_an_item():
    items, events = run([[D("egg", 6), D("milk", 1)], [D("egg", 6)]])
    assert items["milk"].status == "active" and items["milk"].misses == 1
    items, events = run([[D("egg", 6), D("milk", 1)], [D("egg", 6)], [D("egg", 6)]])
    assert items["milk"].status == "gone"
    assert [e.kind for e in events[2]] == ["removed"]


def test_seen_again_resets_misses():
    items, _ = run([[D("milk", 1)], [], [D("milk", 1)], []])
    assert items["milk"].status == "active"


def test_restock_after_gone_reuses_the_row_with_fresh_dates():
    items, events = run([[D("milk", 1)], [], [], [D("milk", 2)]])
    m = items["milk"]
    assert m.status == "active" and m.quantity == 2
    assert m.first_seen == T0 + timedelta(hours=36)
    assert "restocked" in events[3][0].detail


def test_count_follows_latest_sighting():
    items, events = run([[D("egg", 10)], [D("egg", 6)]])
    assert items["egg"].quantity == 6
    assert events[1][0].kind == "quantity" and events[1][0].detail == "10 -> 6"


def test_other_locations_are_untouched():
    items, _ = reconcile([], [D("banana", 4)], "counter", T0)
    items, _ = reconcile(items, [D("milk", 1)], "fridge", T0 + timedelta(hours=1))
    items, _ = reconcile(items, [], "fridge", T0 + timedelta(hours=2))
    items, _ = reconcile(items, [], "fridge", T0 + timedelta(hours=3))
    by = {(i.key, i.location): i for i in items}
    assert by[("banana", "counter")].status == "active"
    assert by[("milk", "fridge")].status == "gone"


def test_expiry_uses_shelf_life_and_ripeness_and_only_moves_earlier():
    items, _ = run([[D("banana", 3, stage="ripe")]], location="counter")
    b = items["banana"]
    expected = T0 + timedelta(days=lookup("banana").shelf_life("counter") * 0.7)
    assert b.expires_at == expected
    items, events = run([[D("banana", 3, stage="ripe")], [D("banana", 3, stage="overripe")]], location="counter")
    assert items["banana"].expires_at < expected
    assert events[1][0].kind == "stage"
    # A later, more optimistic model estimate never pushes expiry back out.
    items, _ = run([[D("banana", 3, stage="ripe", days=1)], [D("banana", 3, stage="ripe", days=9)]], location="counter")
    assert items["banana"].expires_at == T0 + timedelta(days=1)


def test_zero_quantity_detections_are_ignored():
    items, _ = run([[D("milk", 0)]])
    assert items == {}


def test_ripe_only_shortens_life_for_fruit_that_keeps_ripening():
    items, _ = run([[D("apple", 4, stage="ripe"), D("banana", 4, stage="ripe")]], location="counter")
    assert items["apple"].expires_at == T0 + timedelta(days=lookup("apple").shelf_life("counter"))
    assert items["banana"].expires_at < T0 + timedelta(days=lookup("banana").shelf_life("counter"))
    items, _ = run([[D("apple", 4, stage="overripe")]], location="counter")
    assert items["apple"].expires_at < T0 + timedelta(days=lookup("apple").shelf_life("counter"))
