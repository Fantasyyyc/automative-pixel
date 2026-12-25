"""Unit tests for core Automative Pixel logic (no device or API keys required)."""
from __future__ import annotations

import pytest

from actions import do_inspect_item
from graph import format_memory
from guardrails import check_guardrail
from tools import ExtractedItem, _merge_items


# Guardrails

def test_guardrail_blocks_sensitive_package() -> None:
    tool_calls = [{"name": "click", "args": {"id": 1, "target_text": "Далее"}}]
    payload = check_guardrail(tool_calls, app="ru.sberbankmobile", elements=[], el_map={})
    assert payload is not None
    assert payload["type"] == "guardrail"
    assert payload["options"] == ["approve", "reject"]


@pytest.mark.parametrize("label", ["Перейти к оформлению", "Оплатить заказ", "Pay now", "Checkout"])
def test_guardrail_blocks_risky_labels(label: str) -> None:
    elements = [{"id": 10, "text": label, "desc": "", "cx": 0.5, "cy": 0.8}]
    tool_calls = [{"name": "click", "args": {"id": 10, "target_text": label}}]
    payload = check_guardrail(tool_calls, app="ru.ozon.app.android", elements=elements, el_map={})
    assert payload is not None
    assert payload["tool"] == "click"


def test_guardrail_blocks_click_vision_near_risky_element() -> None:
    elements = [{"id": 7, "text": "Оформить кредит", "desc": "", "cx": 0.50, "cy": 0.70}]
    tool_calls = [{"name": "click_vision", "args": {"x": 0.52, "y": 0.71}}]
    payload = check_guardrail(tool_calls, app="ru.ozon.app.android", elements=elements, el_map={})
    assert payload is not None
    assert payload["tool"] == "click_vision"


def test_guardrail_allows_safe_actions() -> None:
    elements = [{"id": 5, "text": "В корзину", "desc": "", "cx": 0.5, "cy": 0.9}]
    tool_calls = [
        {"name": "click", "args": {"id": 5, "target_text": "В корзину"}},
        {"name": "scroll", "args": {"direction": "scroll_down", "multiplier": 1}},
    ]
    payload = check_guardrail(tool_calls, app="ru.ozon.app.android", elements=elements, el_map={})
    assert payload is None


# Memory merge and formatting

def test_merge_items_preserves_original_step_found_and_keeps_longer_details() -> None:
    mem = _merge_items({}, [ExtractedItem(name="Digma DDR5 16GB", price=26290, details="short")], step=5)
    mem = _merge_items(
        mem,
        [ExtractedItem(name="Digma DDR5 16GB", price=26290, details="DDR5 5200MHz CL42 DIMM 16GB")],
        step=14,
    )
    assert len(mem) == 1
    entry = next(iter(mem.values()))
    assert entry["step_found"] == 5
    assert entry["details"] == "DDR5 5200MHz CL42 DIMM 16GB"


def test_merge_items_deduplicates_noprice_both_directions() -> None:
    # 1. noprice -> priced upgrade preserves original step_found
    mem = _merge_items({}, [ExtractedItem(name="KingDian DDR5 16GB", price=None, details="5600MHz RGB")], step=3)
    mem = _merge_items(mem, [ExtractedItem(name="KingDian DDR5 16GB", price=23353, details="5600MHz")], step=7)
    assert len(mem) == 1
    entry = next(iter(mem.values()))
    assert entry["price"] == 23353
    assert entry["step_found"] == 3
    assert entry["details"] == "5600MHz RGB"

    # 2. Re-saving without price must not create a second "_noprice" entry
    mem = _merge_items(mem, [ExtractedItem(name="KingDian DDR5 16GB", price=None, details="short")], step=9)
    assert len(mem) == 1


def test_format_memory_renders_explicit_prices_and_distances() -> None:
    assert format_memory({}, step=5) == "Memory is empty"

    mem = {
        "k1": {"name": "Item A", "price": 23353, "details": "16GB 5600MHz", "step_found": 4},
        "k2": {"name": "Item B", "price": None, "details": "specs", "step_found": 9},
    }
    rendered = format_memory(mem, step=9)
    assert "Price: 23353" in rendered
    assert "Distance: 5 steps UP" in rendered
    assert "Price: N/A" in rendered
    assert "Distance: 0 steps DOWN" in rendered


# Batch card inspection

class _FakeAndroid:
    def __init__(self, card_results: dict[int, tuple[str, bool]], after_back_texts: set[str]) -> None:
        self._card_results = card_results
        self._after_back_texts = after_back_texts
        self.clicks: list[int] = []
        self.backs: int = 0

    def click_by_id(self, el_map: dict, tid: int) -> bool:
        self.clicks.append(tid)
        return tid in el_map

    def inspect_card_text(self, debug_prefix: str | None = None, base_texts: set[str] | None = None) -> tuple[str, bool]:
        return self._card_results[self.clicks[-1]]

    def press_back(self) -> None:
        self.backs += 1

    def dump_screen_texts(self) -> set[str]:
        return set(self._after_back_texts)


def test_do_inspect_item_skips_back_when_unchanged_and_aborts_on_wrong_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("actions.time.sleep", lambda _s: None)
    els = [
        {"id": 1, "text": "Card One", "desc": ""},
        {"id": 2, "text": "Card Two", "desc": ""},
        {"id": 3, "text": "Card Three", "desc": ""},
    ]
    el_map = {e["id"]: e for e in els}
    android = _FakeAndroid(
        card_results={
            1: ("", False),                 # missed click -> must NOT press_back
            2: ("Full specs card 2", True), # opens card -> press_back lands on wrong screen
            3: ("Full specs card 3", True), # must NOT be clicked after abort
        },
        after_back_texts={"Главная", "Каталог", "Банк"},
    )

    out = do_inspect_item(android, {"ids": [1, 2, 3]}, els, el_map, known_norm_names=set(), step=6)
    assert android.clicks == [1, 2]
    assert android.backs == 1
    assert "SKIPPED" in out
    assert "Full specs card 2" in out
    assert "BATCH ABORTED" in out


def test_do_inspect_item_completes_full_batch_when_returning_to_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("actions.time.sleep", lambda _s: None)
    els = [
        {"id": 1, "text": "Card One", "desc": ""},
        {"id": 2, "text": "Card Two", "desc": ""},
    ]
    el_map = {e["id"]: e for e in els}
    android = _FakeAndroid(
        card_results={
            1: ("Specs 1", True),
            2: ("Specs 2", True),
        },
        after_back_texts={"Card One", "Card Two"},
    )

    out = do_inspect_item(android, {"ids": [1, 2]}, els, el_map, known_norm_names=set(), step=4)
    assert android.clicks == [1, 2]
    assert android.backs == 2
    assert "Specs 1" in out and "Specs 2" in out
    assert "BATCH ABORTED" not in out
