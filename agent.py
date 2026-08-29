"""Agent execution loop and spatial memory management."""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from collections import deque
from typing import Any, Callable, Optional

from actions import do_click, do_click_vision, do_inspect_item, do_launch_app, do_scroll, do_type_text
from ai_client import AIClient
from config import HISTORY_MAXLEN, MAX_STEPS, STEP_SETTLE_WAIT_SEC, logger
from device import AndroidDevice
from parsing import clean_text_for_match
from prompts import build_agent_prompt, build_reporter_prompt


def format_memory(global_memory: dict[str, dict[str, Any]], step: int) -> str:
    """Format spatial memory items with relative step distances."""
    if not global_memory:
        return "Memory is empty"
    lines = []
    for idx, (name, item) in enumerate(global_memory.items()):
        step_found = item.get("step_found", 1)
        dist = max(0, step - step_found)
        direction = "UP" if step > step_found else "DOWN"
        lines.append(
            f"[INDEX {idx}] '{name}' | Specs: {item.get('details')} "
            f"| Found at Step: {step_found} (Distance: {dist} steps {direction})"
        )
    return "\n".join(lines)


def update_memory(
    global_memory: dict[str, dict[str, Any]], known_norm_names: set[str],
    items: list[dict[str, Any]], step: int,
) -> None:
    """Add newly discovered unique items to spatial memory."""
    for item in items:
        name = item.get("name")
        if not name:
            continue
        norm = clean_text_for_match(name)
        if not norm or norm in known_norm_names:
            continue
        known_norm_names.add(norm)
        item["step_found"] = step
        global_memory[name] = item


def compute_list_status(
    elements: list[dict[str, Any]], prev_signature: Optional[frozenset[str]], last_action_was_scroll: bool,
) -> tuple[str, frozenset[str]]:
    """Determine whether list reached the end by comparing visible text signatures after scroll."""
    signature = frozenset(
        clean_text_for_match(f"{el.get('text', '')} {el.get('desc', '')}") for el in elements
    )
    if last_action_was_scroll and prev_signature is not None and signature == prev_signature:
        return "END_OF_LIST_REACHED", signature
    return "IN_PROGRESS", signature


def finish_mission(
    ai: AIClient, android: AndroidDevice, goal: str,
    full_session_log: list[str], global_memory: dict[str, dict[str, Any]],
    reporter_style: str = "", on_report: Optional[Callable[[str], None]] = None,
) -> None:
    """Generate final summary report and notify user/callback."""
    logger.info("MISSION COMPLETE. Summarizing...")
    final_log = "".join(full_session_log)
    final_memory = "\n".join(f"- {name}: {item.get('details')}" for name, item in global_memory.items())
    report = ai.ask_report(build_reporter_prompt(goal, final_log, final_memory, reporter_style))
    if report:
        android.notify(report)
        logger.info("FINAL VERDICT: %s", report)
        if on_report:
            on_report(report)


def run_agent(
    ai: AIClient, android: AndroidDevice, goal: str, installed_apps: list[str],
    reporter_style: str = "", on_report: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> None:
    """Execute main agent perception-action loop until completion or MAX_STEPS."""
    history: deque[dict[str, Any]] = deque(maxlen=HISTORY_MAXLEN)
    global_memory: dict[str, dict[str, Any]] = {}
    known_norm_names: set[str] = set()  # Normalized names for deduplication
    full_session_log: list[str] = []
    failed_targets: set[str] = set()
    last_click_target = ""
    last_action: Optional[str] = None
    prev_signature: Optional[frozenset[str]] = None
    inspection_result = ""  # Single-turn item inspection feedback
    action_feedback = ""   # Single-turn action execution feedback
    apps_str = ", ".join(installed_apps)

    for step in range(1, MAX_STEPS + 1):
        time.sleep(STEP_SETTLE_WAIT_SEC)
        if stop_event is not None and stop_event.is_set():
            logger.warning("Stop signal received — aborting session at step %d.", step)
            return

        app, elements, el_map = android.dump_ui(failed_targets)
        b64_img = android.screenshot_with_marks(elements)
        save_debug_assets(android, step, b64_img)

        list_status, prev_signature = compute_list_status(
            elements, prev_signature, last_action == "scroll_down",
        )

        ui_map = "\n".join(
            f"ID {el['id']}[{el['status']}]: '{el.get('text') or el.get('desc') or '(Icon)'}'"
            for el in elements
        )
        actions_log = (
            " -> ".join(f"{a.get('action')}({a.get('scroll_multiplier', 1)})" for a in history)
            if history else "None"
        )
        prompt = build_agent_prompt(
            goal, app, step, apps_str, ui_map, actions_log, format_memory(global_memory, step),
            list_status, inspection_result or "Нет данных с прошлого шага.",
            action_feedback or "OK — предыдущее действие выполнилось нормально.",
        )
        # Reset single-turn feedback buffers
        inspection_result = ""
        action_feedback = ""

        logger.info("--- STEP %d ---", step)
        res = ai.ask_action(prompt, b64_img)
        if not res:
            continue

        logger.info("AI RESPONSE:\n%s", json.dumps(res, indent=2, ensure_ascii=False))
        full_session_log.append(
            f"Step {step}: Reasoning: {res.get('reasoning')} | Action: {json.dumps(res.get('action'))}\n"
        )
        update_memory(global_memory, known_norm_names, res.get("extracted_new_items", []), step)

        cmd = res.get("action") or {"action": "wait"}
        act = cmd.get("action")
        target_text = str(res.get("target_element_text", "")).strip()

        # Trap detection: blacklist target if immediate next action is back
        if act == "back" and history and history[-1].get("action") == "click" and last_click_target:
            logger.warning("TRAP DETECTED. Blacklisting: '%s'", last_click_target)
            failed_targets.add(last_click_target)
        if act == "click":
            last_click_target = clean_text_for_match(target_text)

        history.append(cmd)
        last_action = act

        try:
            if act == "stop":
                finish_mission(
                    ai, android, goal, full_session_log, global_memory,
                    reporter_style=reporter_style, on_report=on_report,
                )
                return
            if act == "launch_app":
                do_launch_app(android, cmd, installed_apps)
            elif act == "click":
                if not do_click(android, cmd, target_text, elements, el_map):
                    action_feedback = (
                        f"click FAILED to resolve (requested id={cmd.get('id')}, text={target_text!r}). "
                        "Nothing happened on screen — do not assume it succeeded, re-check the fresh XML MAP below."
                    )
            elif act == "click_vision":
                if not do_click_vision(android, cmd):
                    action_feedback = f"click_vision FAILED — no valid coordinates in {cmd}."
            elif act == "type_text":
                if not do_type_text(android, cmd, target_text, elements, el_map):
                    action_feedback = (
                        f"type_text: input field NOT resolved (id={cmd.get('id')}, text={target_text!r}) — "
                        "keys were sent blindly and may have landed nowhere useful."
                    )
            elif act in ("scroll_down", "scroll_up"):
                do_scroll(android, cmd)
            elif act == "back":
                android.press_back()
            elif act == "inspect_item":
                inspection_result = do_inspect_item(android, cmd, elements, el_map, known_norm_names, step)
            else:
                logger.warning("Unknown action: %r — skipping", act)
        except Exception:  # noqa: BLE001 - step failure should not terminate session
            logger.exception("EXEC ERROR")

    # Force final report if MAX_STEPS limit is reached
    logger.warning("STEP LIMIT (%d) REACHED without explicit 'stop' — forcing final report.", MAX_STEPS)
    full_session_log.append(
        f"SYSTEM: Step limit ({MAX_STEPS}) reached without explicit 'stop'.\n"
    )
    finish_mission(
        ai, android, goal, full_session_log, global_memory,
        reporter_style=reporter_style, on_report=on_report,
    )


def save_debug_assets(android: AndroidDevice, step: int, b64_img: str) -> None:
    """Save raw UI hierarchy XML and annotated screenshot for debugging."""
    try:
        debug_dir = "debug_dumps"
        os.makedirs(debug_dir, exist_ok=True)

        # 1. Save raw XML dump
        xml_data = android.device.dump_hierarchy(compressed=True)
        xml_path = os.path.join(debug_dir, f"step_{step}_raw.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(xml_data)
        logger.info("💾 [DEBUG] Saved raw XML dump: %s", xml_path)

        # 2. Save annotated screenshot
        img_bytes = base64.b64decode(b64_img)
        img_path = os.path.join(debug_dir, f"step_{step}_marked.jpg")
        with open(img_path, "wb") as f:
            f.write(img_bytes)
        logger.info("💾 [DEBUG] Saved marked screenshot: %s", img_path)

    except Exception:
        logger.exception("[DEBUG] Failed to save debug assets")