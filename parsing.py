"""Pure parsing and UI element matching utilities."""
from __future__ import annotations

import json
import re
from typing import Any, Optional


def parse_json_response(raw: str) -> Optional[dict[str, Any]]:
    """Extract and parse JSON object from LLM response string."""
    if not raw:
        return None
    try:
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
        if match:
            return json.loads(match.group(1))
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1:
            return json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    return None


def clean_text_for_match(text: Any) -> str:
    """Normalize text for fuzzy substring matching."""
    if not text:
        return ""
    return re.sub(r"[^a-zа-яё0-9]", "", str(text).lower())


def resolve_element_id(target_text: str, elements: list[dict[str, Any]]) -> Optional[int]:
    """Find element ID matching target text, prioritizing clickable elements."""
    norm_target = clean_text_for_match(target_text)
    if not norm_target:
        return None
    best_match_id: Optional[int] = None
    for el in elements:
        norm_el = clean_text_for_match(f"{el.get('text', '')} {el.get('desc', '')}")
        if norm_el and (norm_target in norm_el or norm_el in norm_target):
            best_match_id = el["id"]
            if el.get("clickable"):
                break
    return best_match_id


def safe_int(value: Any, default: int = -1) -> int:
    """Convert value to int safely without throwing exceptions."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def extract_vision_coords(
    cmd: dict[str, Any], sw: int, sh: int,
) -> Optional[tuple[float, float]]:
    """Extract normalized (0..1) coordinates from click_vision command."""
    try:
        if "x" in cmd and "y" in cmd:
            return float(cmd["x"]), float(cmd["y"])
        coords = cmd.get("coordinates")
        if isinstance(coords, list) and len(coords) >= 2:
            x, y = float(coords[0]), float(coords[1])
            return (x / sw if x > 1 else x), (y / sh if y > 1 else y)
    except (TypeError, ValueError):
        return None
    return None
