"""Action handlers for executing Automative Pixel commands on the device."""
from __future__ import annotations

import time
from typing import Any

from config import INSPECT_ITEM_WAIT_SEC, LAUNCH_APP_WAIT_SEC, logger
from device import AndroidDevice
from parsing import clean_text_for_match, extract_vision_coords, resolve_element_id, safe_int


def do_launch_app(android: AndroidDevice, cmd: dict[str, Any], installed_apps: list[str]) -> None:
    """Launch the requested application by package name or search match."""
    pkg = cmd.get("app_name") or cmd.get("package") or cmd.get("text")
    if not pkg:
        logger.warning("No package name provided for launch_app!")
        return
    target_pkg = pkg
    for app_installed in installed_apps:
        if pkg.lower() in app_installed.lower() or app_installed.lower() in pkg.lower():
            target_pkg = app_installed
            break
    logger.info("Launching app: %s", target_pkg)
    android.launch_app(target_pkg)
    time.sleep(LAUNCH_APP_WAIT_SEC)


def do_click(
    android: AndroidDevice, cmd: dict[str, Any], target_text: str,
    elements: list[dict[str, Any]], el_map: dict[int, dict[str, Any]],
) -> bool:
    """Execute click action using element ID with fallback to fuzzy text match."""
    tid = safe_int(cmd.get("id"))
    # Fallback to fuzzy text match if ID is invalid or not in current element map
    if tid not in el_map and target_text and target_text.lower() != "null":
        resolved = resolve_element_id(target_text, elements)
        tid = resolved if resolved is not None else tid
    ok = android.click_by_id(el_map, tid)
    if not ok:
        logger.warning("Click target not resolved (text=%r, id=%r)", target_text, cmd.get("id"))
    return ok


def do_click_vision(android: AndroidDevice, cmd: dict[str, Any]) -> bool:
    """Execute click using normalized visual coordinates."""
    coords = extract_vision_coords(cmd, android.sw, android.sh)
    if coords is None:
        logger.warning("click_vision skipped: no valid coordinates in %s", cmd)
        return False
    vx, vy = coords
    android.click_rel(vx, vy)
    return True


def do_type_text(
    android: AndroidDevice, cmd: dict[str, Any], target_text: str,
    elements: list[dict[str, Any]], el_map: dict[int, dict[str, Any]],
) -> bool:
    """Focus input field by ID/text and send text input."""
    tid = safe_int(cmd.get("id"))
    if tid == -1 and target_text and target_text.lower() != "null":
        resolved = resolve_element_id(target_text, elements)
        tid = resolved if resolved is not None else -1

    resolved_ok = android.click_by_id(el_map, tid)
    if resolved_ok:
        from config import TYPE_FOCUS_PAUSE_SEC

        time.sleep(TYPE_FOCUS_PAUSE_SEC)
    else:
        logger.warning("type_text: input field not resolved, sending keys blindly")

    android.type_raw(cmd.get("text", ""))
    return resolved_ok


def do_scroll(android: AndroidDevice, cmd: dict[str, Any]) -> None:
    """Perform directional scroll on the device."""
    direction = cmd.get("action")
    multiplier = safe_int(cmd.get("scroll_multiplier", 1), default=1)
    android.scroll(direction, multiplier)


def do_inspect_item(
    android: AndroidDevice, cmd: dict[str, Any],
    elements: list[dict[str, Any]], el_map: dict[int, dict[str, Any]],
    known_norm_names: set[str], step: int,
) -> str:
    """Batch inspect items: click cards, harvest details via swipe, and navigate back."""
    raw_ids = cmd.get("ids")
    if not raw_ids:
        single = cmd.get("id")
        raw_ids = [single] if single is not None else []

    tids = [t for t in (safe_int(v) for v in raw_ids) if t != -1]
    if not tids:
        logger.warning("inspect_item: no valid IDs provided (cmd=%s)", cmd)
        return ""

    text_by_id = {
        el["id"]: clean_text_for_match(f"{el.get('text', '')} {el.get('desc', '')}")
        for el in elements
    }
    base_texts: set[str] = set()
    for el in elements:
        for attr in ("text", "desc"):
            val = str(el.get(attr, "")).strip()
            if len(val) >= 2:
                base_texts.add(val)

    chunks: list[str] = []
    for idx, tid in enumerate(tids):
        # Skip inspection if item text matches an already collected candidate
        el_norm = text_by_id.get(tid, "")
        if len(el_norm) >= 12 and any(el_norm in k or k in el_norm for k in known_norm_names):
            logger.info("inspect_item: id=%d matches known item — skipping", tid)
            chunks.append(f"[ID {tid}] SKIPPED — item already recorded in memory.")
            continue

        if not android.click_by_id(el_map, tid):
            logger.warning("inspect_item: id=%d not found in element map — skipping", tid)
            continue

        time.sleep(INSPECT_ITEM_WAIT_SEC)
        harvested, screen_changed = android.inspect_card_text(
            debug_prefix=f"step_{step}_inspect_id{tid}",
            base_texts=base_texts,
        )
        if not screen_changed:
            logger.warning("inspect_item: id=%d did not open a card (screen unchanged) — skipping back", tid)
            chunks.append(f"[ID {tid}] SKIPPED — click did not open a product card (wrong/non-card ID).")
            continue

        android.press_back()

        if harvested:
            chunks.append(f"[ID {tid}] {harvested}")
        else:
            logger.warning("inspect_item: id=%d — failed to harvest card text", tid)

        # Before clicking the next ID in the batch, verify press_back actually returned to the list
        if idx < len(tids) - 1 and base_texts:
            after_back = android.dump_screen_texts()
            back_overlap = len(base_texts & after_back) / len(base_texts) if after_back else 0.0
            if back_overlap < 0.50:
                logger.warning(
                    "inspect_item: did not return to list screen after id=%d (overlap=%.2f) — aborting remaining batch",
                    tid,
                    back_overlap,
                )
                chunks.append(
                    f"[BATCH ABORTED after ID {tid}] Screen did not return to the original list; "
                    "stopped inspecting remaining IDs to avoid clicking on the wrong screen."
                )
                break

    return "\n".join(chunks)
