from __future__ import annotations

import base64
import json
import os
import queue
import re
import threading
import time
from typing import Annotated, Any, Callable, Optional, TypedDict, Literal 

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from ai_client import AIClient
from config import (
    AI_BASE_URL,
    AI_MODEL_NAME,
    API_KEYS,
    HISTORY_MAXLEN,
    MAX_PLANNER_QUESTIONS,
    MAX_STEPS,
    STEP_SETTLE_WAIT_SEC,
    logger,
)
from device import AndroidDevice, initialize_system
from parsing import clean_text_for_match
from prompts import PLANNER_SYSTEM_PROMPT, WORKER_SYSTEM_PROMPT, build_agent_prompt, build_planner_prompt, build_reporter_prompt
from tools import build_tools_schema, make_tools
from guardrails import check_guardrail
from gateway import CLIGateway, run_with_gateway


class PlannerDecision(BaseModel):
    """Validated JSON contract returned by the high-reasoning planner."""

    reasoning: str = ""
    current_subgoal: str = ""
    target_items: int = 0
    constraints: list[str] = Field(default_factory=list)
    question_for_user: str = ""
    is_finished: bool = False


class AgentState(TypedDict):
    cmd: dict | None
    action_name: str | None
    step: int
    inspection_result: str
    action_feedback: str
    target_text: str
    full_session_log: list
    global_memory: dict
    history: list
    prompt: str
    screenshot_path: str
    raw_screenshot_path: str
    reporter_style: str
    failed_targets: set
    goal: str
    app: str
    installed_apps: list
    last_action: str
    last_click_target: str
    prev_signature: Any
    elements: list
    el_map: dict
    # Manager / Planner state
    current_subgoal: str
    target_items: int
    constraints: list[str]
    is_finished: bool
    list_status: str
    consecutive_failures: int
    user_notes: list[str]
    pending_question: str
    planner_questions_asked: int
    messages: Annotated[list, add_messages]


def format_memory(global_memory: dict[str, dict[str, Any]], step: int) -> str:
    """Format spatial memory items with relative step distances."""
    if not global_memory:
        return "Memory is empty"
    lines = []
    for idx, (key, item) in enumerate(global_memory.items()):
        title = item.get("name", key)
        price = item.get("price")
        price_str = str(price) if price is not None else "N/A"
        step_found = item.get("step_found", 1)
        dist = max(0, step - step_found)
        direction = "UP" if step > step_found else "DOWN"
        lines.append(
            f"[INDEX {idx}] '{title}' | Price: {price_str} | Specs: {item.get('details')} "
            f"| Found at Step: {step_found} (Distance: {dist} steps {direction})"
        )
    return "\n".join(lines)


def _extract_price_key(item: dict[str, Any]) -> str:
    """Extract currency-agnostic numeric price key from structured `price` field."""
    raw_price = item.get("price")
    if raw_price is None:
        return "na"
    cleaned = re.sub(r"[^\d.,]", "", str(raw_price)).replace(",", ".")
    return cleaned if cleaned else "na"


def update_memory(
    global_memory: dict[str, dict[str, Any]],
    items: list[dict[str, Any]],
    step: int,
) -> None:
    """Upsert discovered items into spatial memory using composite (name, price) key."""
    for item in items:
        name = item.get("name")
        if not name:
            continue
        norm = clean_text_for_match(name)
        if not norm:
            continue

        price_key = _extract_price_key(item)
        key = f"{norm}_{price_key}"

        # Upgrade placeholder entry without price if a priced entry for the same item arrives
        na_key = f"{norm}_na"
        if price_key != "na" and na_key in global_memory and key not in global_memory:
            global_memory[key] = global_memory.pop(na_key)

        new_details = str(item.get("details") or "")
        existing = global_memory.get(key)
        if existing is not None:
            old_details = str(existing.get("details") or "")
            if len(new_details) > len(old_details):
                global_memory[key] = {**existing, **item, "name": name, "step_found": step}
            continue

        global_memory[key] = {**item, "name": name, "step_found": step}


def compute_list_status(
    elements: list[dict[str, Any]],
    prev_signature: Optional[frozenset[str]],
    last_action_was_scroll: bool,
) -> tuple[str, frozenset[str]]:
    """Determine whether list reached the end by comparing visible text signatures after scroll."""
    signature = frozenset(
        clean_text_for_match(f"{el.get('text', '')} {el.get('desc', '')}") for el in elements
    )
    if last_action_was_scroll and prev_signature is not None and signature == prev_signature:
        return "END_OF_LIST_REACHED", signature
    return "IN_PROGRESS", signature


def finish_mission(
    ai: AIClient,
    android: AndroidDevice,
    goal: str,
    full_session_log: list[str],
    global_memory: dict[str, dict[str, Any]],
    reporter_style: str = "",
    on_report: Optional[Callable[[str], None]] = None,
) -> None:
    """Generate final summary report and notify user/callback."""
    logger.info("MISSION COMPLETE. Summarizing...")
    final_log = "".join(full_session_log)
    final_memory = "\n".join(
        f"- {item.get('name', key)}: {item.get('details')}" for key, item in global_memory.items()
    )
    report_text = ai.ask_report(build_reporter_prompt(goal, final_log, final_memory, reporter_style))
    if report_text:
        android.notify(report_text)
        logger.info("FINAL VERDICT: %s", report_text)
        if on_report:
            on_report(report_text)


def format_actions_log(recent_history: list[dict[str, Any]]) -> str:
    """Format recent tool/action history with arguments for planner & worker."""
    if not recent_history:
        return "None"
    parts: list[str] = []
    for step_cmd in recent_history:
        act = step_cmd.get("action") or "unknown"
        args_list: list[str] = []
        for key, value in step_cmd.items():
            if key == "action":
                continue
            args_list.append(f"{key}={repr(value)}")
        args_str = ", ".join(args_list)
        parts.append(f"{act}({args_str})" if args_str else act)
    return " -> ".join(parts)


def save_debug_assets(
    android: AndroidDevice,
    step: int,
    b64_marked: str,
    b64_raw: str = "",
) -> tuple[str, str]:
    """Save raw UI hierarchy XML, marked screenshot, and raw screenshot for debugging."""
    try:
        debug_dir = "debug_dumps"
        os.makedirs(debug_dir, exist_ok=True)

        # 1. Save raw XML dump
        xml_data = android.device.dump_hierarchy(compressed=True)
        xml_path = os.path.join(debug_dir, f"step_{step}_raw.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(xml_data)
        logger.info("💾 [DEBUG] Saved raw XML dump: %s", xml_path)

        # 2. Save annotated screenshot (for worker)
        marked_path = os.path.join(debug_dir, f"step_{step}_marked.jpg")
        with open(marked_path, "wb") as f:
            f.write(base64.b64decode(b64_marked))
        logger.info("💾 [DEBUG] Saved marked screenshot: %s", marked_path)

        # 3. Save clean raw screenshot (for planner)
        raw_path = ""
        if b64_raw:
            raw_path = os.path.join(debug_dir, f"step_{step}_raw.jpg")
            with open(raw_path, "wb") as f:
                f.write(base64.b64decode(b64_raw))
        return marked_path, raw_path

    except Exception:
        logger.exception("[DEBUG] Failed to save debug assets")
        return "", ""


def create_initial_state(
    goal: str,
    app: str,
    installed_apps: list[str],
    reporter_style: str = "",
) -> AgentState:
    """Create a fresh initial AgentState dictionary for a new agent session."""
    return {
        "cmd": None,
        "action_name": None,
        "step": 0,
        "inspection_result": "",
        "action_feedback": "",
        "target_text": "",
        "full_session_log": [],
        "global_memory": {},
        "history": [],
        "prompt": "",
        "screenshot_path": "",
        "raw_screenshot_path": "",
        "reporter_style": reporter_style,
        "failed_targets": set(),
        "goal": goal,
        "app": app,
        "installed_apps": installed_apps,
        "last_action": "",
        "last_click_target": "",
        "prev_signature": None,
        "elements": [],
        "el_map": {},
        "current_subgoal": "",
        "target_items": 0,
        "constraints": [],
        "is_finished": False,
        "list_status": "IN_PROGRESS",
        "consecutive_failures": 0,
        "user_notes": [],
        "pending_question": "",
        "planner_questions_asked": 0,
        "messages": [],
    }


def _drain_user_inbox(user_inbox: Optional[queue.Queue[str]]) -> list[str]:
    """Drain all pending live user messages without blocking."""
    if user_inbox is None:
        return []
    messages: list[str] = []
    while True:
        try:
            msg = user_inbox.get_nowait()
        except queue.Empty:
            break
        if msg and msg.strip():
            messages.append(msg.strip())
    return messages


def _format_user_notes(user_notes: list[str]) -> str:
    """Format accumulated user answers and live instructions for prompts."""
    if not user_notes:
        return ""
    return "\n".join(f"- {note}" for note in user_notes)


def build_graph(
    ai: Optional[AIClient],
    android: Optional[AndroidDevice],
    on_report: Optional[Callable[[str], None]] = None,
    on_notify: Optional[Callable[[str], None]] = None,
    checkpointer: Any = None,
    user_inbox: Optional[queue.Queue[str]] = None,
    stop_event: Optional[threading.Event] = None,
):
    """Build and compile the LangGraph state machine with external clients bound via closure."""
    worker_tools = make_tools(android, on_notify=on_notify)
    worker_tools_schema = build_tools_schema(worker_tools)
    tool_node = ToolNode(worker_tools)

    def planner(state: AgentState) -> dict:
        step = state["step"]
        goal = state["goal"]
        app = state["app"]
        installed_apps = state["installed_apps"]
        global_memory = state["global_memory"]
        list_status = state["list_status"]
        history = state["history"]
        action_feedback = state["action_feedback"]
        previous_subgoal = state["current_subgoal"]
        target_items = state["target_items"]
        action_name = state["action_name"]
        consecutive_failures = state["consecutive_failures"]
        planner_img_path = state["raw_screenshot_path"] or state["screenshot_path"]
        full_session_log = list(state["full_session_log"])
        user_notes = list(state["user_notes"])
        questions_remaining = max(0, MAX_PLANNER_QUESTIONS - state["planner_questions_asked"])

        # Drain any live messages that arrived while planner was about to run
        new_inbox_msgs = _drain_user_inbox(user_inbox)
        if new_inbox_msgs:
            user_notes.extend(f"User: {m}" for m in new_inbox_msgs)
            extra_feedback = "USER MESSAGE: " + " | ".join(new_inbox_msgs)
            action_feedback = f"{action_feedback} | {extra_feedback}" if action_feedback else extra_feedback

        if action_feedback.startswith("USER MESSAGE:") or new_inbox_msgs:
            replan_reason = "User sent live instruction/correction mid-task — adapt plan immediately."
        elif action_feedback.startswith("USER ANSWERED:"):
            replan_reason = "User answered clarifying question — incorporate answer into plan."
        elif action_name == "ask_user":
            replan_reason = "User answered agent's question — update plan/constraints accordingly."
        elif step == 0:
            replan_reason = "Initial planning before first screen capture."
        elif consecutive_failures >= 2:
            replan_reason = f"Worker stuck ({consecutive_failures} consecutive action failures)."
        elif action_name == "subgoal_done":
            replan_reason = "Worker reported current subgoal is complete."
        elif target_items > 0 and len(global_memory) >= target_items:
            replan_reason = f"Target item count reached ({len(global_memory)}/{target_items}). Time to compare and pick winner."
        elif list_status == "END_OF_LIST_REACHED":
            replan_reason = "End of list reached. Time to compare collected items and pick winner."
        else:
            replan_reason = "Replanning requested."

        b64_img: Optional[str] = None
        if android is not None and step > 0:
            try:
                time.sleep(STEP_SETTLE_WAIT_SEC)
                dump_app, _, _ = android.dump_ui(set())
                if dump_app and dump_app != "Unknown":
                    app = dump_app
                b64_img, _ = android.screenshot_pair([])
                os.makedirs("debug_dumps", exist_ok=True)
                planner_img_path = os.path.join("debug_dumps", f"step_{step}_planner_raw.jpg")
                with open(planner_img_path, "wb") as f:
                    f.write(base64.b64decode(b64_img))
            except Exception:  # noqa: BLE001
                logger.exception("Planner failed to capture fresh screenshot — falling back to last saved frame")
                b64_img = None

        if b64_img is None and planner_img_path and os.path.exists(planner_img_path):
            with open(planner_img_path, "rb") as f:
                b64_img = base64.b64encode(f.read()).decode("utf-8")

        recent_history = history[-HISTORY_MAXLEN:]
        actions_log = format_actions_log(recent_history)
        apps_str = ", ".join(installed_apps)
        planner_prompt = build_planner_prompt(
            goal=goal,
            step=step,
            app=app,
            apps_str=apps_str,
            memory_str=format_memory(global_memory, step),
            list_status=list_status,
            actions_log=actions_log,
            action_feedback=action_feedback,
            previous_subgoal=previous_subgoal,
            items_collected=len(global_memory),
            replan_reason=replan_reason,
            user_notes=_format_user_notes(user_notes),
            questions_remaining=questions_remaining,
        )

        logger.info("=== PLANNER (step=%d | app=%s | reason=%s) ===", step, app, replan_reason)
        raw = ai.ask_plan(PLANNER_SYSTEM_PROMPT, planner_prompt, b64_image=b64_img)
        if not raw:
            logger.warning("Planner returned empty response — keeping fallback subgoal.")
            decision = PlannerDecision(
                reasoning="Fallback: planner API failed",
                current_subgoal=previous_subgoal or goal,
                target_items=target_items,
                constraints=state["constraints"],
                is_finished=False,
            )
        else:
            try:
                decision = PlannerDecision.model_validate(raw)
            except Exception:  # noqa: BLE001
                logger.exception("Planner JSON validation failed: %s", raw)
                decision = PlannerDecision(
                    reasoning="Fallback: validation error",
                    current_subgoal=previous_subgoal or goal,
                    target_items=target_items,
                    constraints=state["constraints"],
                    is_finished=False,
                )

        logger.info("PLANNER DECISION:\n%s", decision.model_dump_json(indent=2))
        full_session_log.append(
            f"[PLANNER @ Step {step}] ({replan_reason}) -> "
            f"subgoal={decision.current_subgoal!r}, target_items={decision.target_items}, "
            f"is_finished={decision.is_finished} | Reasoning: {decision.reasoning}\n"
        )

        pending_q = decision.question_for_user.strip() if questions_remaining > 0 else ""
        if pending_q:
            full_session_log.append(f"[PLANNER @ Step {step}] Asking user: {pending_q}\n")
        return {
            "app": app,
            "raw_screenshot_path": planner_img_path,
            "current_subgoal": decision.current_subgoal or previous_subgoal or goal,
            "target_items": max(0, decision.target_items),
            "constraints": decision.constraints,
            "pending_question": pending_q,
            "is_finished": False if pending_q else decision.is_finished,
            "consecutive_failures": 0,
            "last_click_target": "",
            "action_feedback": "",
            "user_notes": user_notes,
            "full_session_log": full_session_log,
        }

    def ask_planner_question(state: AgentState) -> dict:
        question = state["pending_question"]
        answer = interrupt({"type": "ask_user", "question": question})
        return {
            "user_notes": [*state["user_notes"], f"Q: {question} -> User: {answer}"],
            "pending_question": "",
            "planner_questions_asked": state["planner_questions_asked"] + 1,
            "action_feedback": f"USER ANSWERED: {answer}",
        }

    def screen(state: AgentState) -> dict:
        step = state["step"] + 1
        goal = state["goal"]
        installed_apps = state["installed_apps"]
        history = state["history"]
        global_memory = state["global_memory"]
        failed_targets = state["failed_targets"]
        prev_signature = state["prev_signature"]
        last_action = state["last_action"]
        inspection_result = state["inspection_result"]
        action_feedback = state["action_feedback"]
        consecutive_failures = state["consecutive_failures"]

        time.sleep(STEP_SETTLE_WAIT_SEC)
        app, elements, el_map = android.dump_ui(failed_targets)
        b64_raw, b64_marked = android.screenshot_pair(elements)
        screenshot_path, raw_screenshot_path = save_debug_assets(android, step, b64_marked, b64_raw)

        old_signature = prev_signature
        last_cmd = state["cmd"] or {}
        scrolled_down = last_action == "scroll_down" or (
            last_action == "scroll" and last_cmd.get("direction") == "scroll_down"
        )
        scrolled_up = last_action == "scroll_up" or (
            last_action == "scroll" and last_cmd.get("direction") == "scroll_up"
        )
        list_status, prev_signature = compute_list_status(
            elements, prev_signature, scrolled_down,
        )

        # Detect dead/no-op UI actions (only if action itself did not already report a failure)
        if (
            not action_feedback
            and old_signature is not None
            and prev_signature == old_signature
            and scrolled_up
        ):
            consecutive_failures += 1
            action_feedback = (
                "WARNING: Already at the TOP of the list — scroll_up did NOT change the screen! "
                "Stop scrolling up; try scrolling down or another action."
            )
            logger.warning("Top of list / stuck scroll_up detected (%d in a row)", consecutive_failures)
        elif (
            not action_feedback
            and old_signature is not None
            and prev_signature == old_signature
            and scrolled_down
        ):
            consecutive_failures += 1
            action_feedback = (
                "WARNING: scroll_down did NOT change the screen at all! "
                "You may be at the bottom of the page or swiping on a non-scrollable area — "
                "stop repeating scroll_down and try another action (e.g. press_back, click, or subgoal_done)."
            )
            logger.warning("Bottom of list / stuck scroll_down detected (%d in a row)", consecutive_failures)
        elif (
            not action_feedback
            and old_signature is not None
            and prev_signature == old_signature
            and last_action in ("click", "click_vision", "type_text", "back", "press_back", "launch_app")
        ):
            consecutive_failures += 1
            failed_id = last_cmd.get("id")
            target_desc = f" on id={failed_id}" if failed_id is not None else ""
            ban_hint = (
                f"Do NOT click id={failed_id} again — use click_vision on the visual icon center, another id, or 'press_back'."
                if failed_id is not None
                else "Do NOT repeat the same action — try another element, click_vision, or 'press_back'."
            )
            action_feedback = (
                f"WARNING: Previous '{last_action}'{target_desc} did NOT change the screen at all! {ban_hint}"
            )
            logger.warning("Stuck screen detected (%d in a row) after '%s'%s", consecutive_failures, last_action, target_desc)
        elif old_signature is not None and prev_signature != old_signature and not action_feedback:
            consecutive_failures = 0

        ui_map = "\n".join(
            f"ID {el['id']}[{el['status']}]: '{el.get('text') or el.get('desc') or '(Icon)'}'"
            for el in elements
        )
        recent_history = history[-HISTORY_MAXLEN:]
        actions_log = format_actions_log(recent_history)
        apps_str = ", ".join(installed_apps)

        prompt = build_agent_prompt(
            goal,
            app,
            step,
            apps_str,
            ui_map,
            actions_log,
            format_memory(global_memory, step),
            list_status,
            inspection_result or "Нет данных с прошлого шага.",
            action_feedback or "OK — предыдущее действие выполнилось нормально.",
            current_subgoal=state["current_subgoal"],
            constraints="; ".join(state["constraints"]),
            target_items=state["target_items"],
            use_tools=True,
            user_notes=_format_user_notes(state["user_notes"]),
        )

        return {
            "step": step,
            "app": app,
            "elements": elements,
            "el_map": el_map,
            "screenshot_path": screenshot_path,
            "raw_screenshot_path": raw_screenshot_path,
            "prev_signature": prev_signature,
            "list_status": list_status,
            "prompt": prompt,
            "consecutive_failures": consecutive_failures,
            "inspection_result": "",
            "action_feedback": "",
        }

    def llm(state: AgentState) -> dict:
        step = state["step"]
        screenshot_path = state["screenshot_path"]
        prompt = state["prompt"]
        full_session_log = list(state["full_session_log"])
        failed_targets = set(state["failed_targets"])
        last_click_target = state["last_click_target"]
        history = list(state["history"])

        logger.info("--- STEP %d (app=%s) ---", step, state["app"])
        if not screenshot_path:
            logger.error("No screenshot_path in state — skipping LLM call")
            return {"cmd": None, "action_name": None}

        with open(screenshot_path, "rb") as f:
            b64_img = base64.b64encode(f.read()).decode("utf-8")

        res = ai.ask_tools(
            prompt,
            b64_img,
            worker_tools_schema,
            system_prompt=WORKER_SYSTEM_PROMPT,
        )
        if not res or not res.get("tool_calls"):
            return {"cmd": None, "action_name": None}

        reasoning = res.get("reasoning", "")
        if reasoning:
            logger.info("AI REASONING:\n%s", reasoning)
        tool_calls = res["tool_calls"]
        logger.info("AI TOOL CALLS:\n%s", json.dumps(tool_calls, indent=2, ensure_ascii=False))
        reasoning_note = f"Reasoning: {reasoning} | " if reasoning else ""
        full_session_log.append(
            f"Step {step}: {reasoning_note}Tool calls: {json.dumps(tool_calls, ensure_ascii=False)}\n"
        )

        primary_tc = next((tc for tc in reversed(tool_calls) if tc["name"] != "save_items"), tool_calls[-1])
        act = primary_tc["name"]
        args = primary_tc.get("args") or {}
        cmd = {"action": act, **args}
        target_text = str(args.get("target_text", "")).strip()

        # Trap detection: blacklist target only if clicking navigated somewhere and immediate next action is press_back
        # (skip when consecutive_failures > 0, meaning the click didn't change the screen at all; cleared on replan)
        if (
            act == "press_back"
            and state["consecutive_failures"] == 0
            and history
            and history[-1].get("action") == "click"
            and last_click_target
        ):
            logger.warning("TRAP DETECTED. Blacklisting: '%s'", last_click_target)
            failed_targets.add(last_click_target)
        last_click_target = clean_text_for_match(target_text) if act == "click" else ""

        history.append(cmd)
        last_action = act
        ai_msg = AIMessage(content=res.get("content", ""), tool_calls=tool_calls)

        return {
            "action_name": act,
            "history": history,
            "last_click_target": last_click_target,
            "last_action": last_action,
            "full_session_log": full_session_log,
            "failed_targets": failed_targets,
            "cmd": cmd,
            "target_text": target_text,
            "messages": [ai_msg],
        }

    def guardrail(state: AgentState) -> Command[Literal["tools", "screen"]]:
        last_msg = state["messages"][-1]
        app = state["app"]
        elements = state["elements"]
        el_map = state["el_map"]
        tool_calls = getattr(last_msg, "tool_calls", [])
        violation = check_guardrail(tool_calls, app, elements, el_map)
        if violation is None:
            return Command(goto="tools")

        decision = interrupt(violation)
        if str(decision).strip().lower() in ("approve", "yes", "y", "да"):
            return Command(goto="tools")
        updated_notes = [*state["user_notes"], f"GUARDRAIL REJECTED: {violation['reason']}"]
        return Command(
            goto="screen",
            update={
                "user_notes": updated_notes,
                "action_feedback": (
                    f"BLOCKED BY USER GUARDRAIL: {violation['reason']}. "
                    "Choose a safe alternative."
                ),
            },
        )



    def post_tool(state: AgentState) -> dict:
        messages = state["messages"]
        action_feedback = state["action_feedback"]
        consecutive_failures = state["consecutive_failures"]

        recent_tool_msgs: list[ToolMessage] = []
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                break
            if isinstance(msg, ToolMessage):
                recent_tool_msgs.append(msg)

        error_parts = [
            str(m.content)
            for m in reversed(recent_tool_msgs)
            if any(marker in str(m.content) for marker in ("FAILED", "NOT resolved", "Error:"))
        ]
        subgoal_parts = [
            str(m.content)
            for m in reversed(recent_tool_msgs)
            if str(m.content).startswith("Subgoal completed:")
        ]
        if error_parts:
            action_feedback = " | ".join(error_parts)
            consecutive_failures += 1
        elif subgoal_parts:
            action_feedback = " | ".join(subgoal_parts)

        user_notes = list(state["user_notes"])
        new_inbox_msgs = _drain_user_inbox(user_inbox)
        if new_inbox_msgs:
            user_notes.extend(f"User: {m}" for m in new_inbox_msgs)
            action_feedback = "USER MESSAGE: " + " | ".join(new_inbox_msgs)

        return {
            "action_feedback": action_feedback,
            "consecutive_failures": consecutive_failures,
            "user_notes": user_notes,
        }

    def report(state: AgentState) -> dict:
        goal = state["goal"]
        full_session_log = list(state["full_session_log"])
        global_memory = state["global_memory"]
        reporter_style = state["reporter_style"]
        action_name = state["action_name"]
        is_finished = state["is_finished"]

        if action_name != "stop" and not is_finished:
            logger.warning("STEP LIMIT (%d) REACHED without explicit 'stop' — forcing final report.", MAX_STEPS)
            full_session_log.append(
                f"SYSTEM: Step limit ({MAX_STEPS}) reached without explicit 'stop'.\n"
            )

        finish_mission(
            ai,
            android,
            goal,
            full_session_log,
            global_memory,
            reporter_style=reporter_style,
            on_report=on_report,
        )
        return {"full_session_log": full_session_log}

    def route_after_planner(state: AgentState) -> str:
        if stop_event is not None and stop_event.is_set():
            return "stop_now"
        if state["pending_question"]:
            return "ask_user"
        if state["is_finished"]:
            return "finish"
        return "run_worker"

    def router_1(state: AgentState) -> str:
        if stop_event is not None and stop_event.is_set():
            return "stop_now"
        step = state["step"]
        act = state["action_name"]

        if act is None:
            return "stop / limit" if step >= MAX_STEPS else "retry"
        return "execute"

    # Recheck stop signal / steps count / user messages / subgoal completion / stuck status
    def router_2(state: AgentState) -> str:
        if stop_event is not None and stop_event.is_set():
            return "stop_now"
        step = state["step"]
        act = state["action_name"]
        target_items = state["target_items"]
        global_memory = state["global_memory"]
        list_status = state["list_status"]

        if step >= MAX_STEPS:
            return "limit_reached"
        if act == "ask_user":
            return "replan"
        if state["action_feedback"].startswith("USER MESSAGE:"):
            return "replan"
        if act == "subgoal_done":
            return "replan"
        if state["consecutive_failures"] >= 2:
            return "stuck_replan"
        if target_items > 0 and (len(global_memory) >= target_items or list_status == "END_OF_LIST_REACHED"):
            return "replan"
        return "next_step"

    agent = StateGraph(AgentState)

    agent.add_node("planner", planner)
    agent.add_node("ask_planner_question", ask_planner_question)
    agent.add_node("screen", screen)
    agent.add_node("llm", llm)
    agent.add_node("tools", tool_node)
    agent.add_node("post_tool", post_tool)
    agent.add_node("report", report)
    agent.add_node("guardrail", guardrail)
    

    agent.add_edge(START, "planner")
    agent.add_edge("ask_planner_question", "planner")
    agent.add_edge("screen", "llm")
    agent.add_edge("tools", "post_tool")
    agent.add_edge("report", END)

    agent.add_conditional_edges(
        "planner",
        route_after_planner,
        {
            "stop_now": END,
            "ask_user": "ask_planner_question",
            "finish": "report",
            "run_worker": "screen",
        },
    )

    agent.add_conditional_edges(
        "llm",
        router_1,
        {
            "stop_now": END,
            "stop / limit": "report",
            "retry": "screen",
            "execute": "guardrail",
        },
    )

    agent.add_conditional_edges(
        "post_tool",
        router_2,
        {
            "stop_now": END,
            "limit_reached": "report",
            "replan": "planner",
            "stuck_replan": "planner",
            "next_step": "screen",
        },
    )

    return agent.compile(checkpointer=checkpointer)


# Unbound graph instance for `langgraph dev` visualization
app = build_graph(None, None)


if __name__ == "__main__":
    import sys

    goal = " ".join(sys.argv[1:]).strip()
    if not goal:
        goal = input("\n[Goal] > ").strip()
    if not goal:
        raise SystemExit("No goal provided.")

    ai = AIClient(AI_BASE_URL, API_KEYS, AI_MODEL_NAME)
    android = initialize_system()
    gw = CLIGateway()
    live_app = build_graph(
        ai,
        android,
        on_report=gw.report,
        on_notify=gw.notify,
        checkpointer=InMemorySaver(),
    )

    initial_state = create_initial_state(
        goal=goal,
        app=android.foreground_app(),
        installed_apps=android.installed_apps(),
    )
    final = run_with_gateway(
        live_app,
        initial_state,
        config={"configurable": {"thread_id": "cli-session"}, "recursion_limit": MAX_STEPS * 4},
        gateway=gw,
    )
    print(final["full_session_log"])
