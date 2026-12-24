"""Native LangGraph tools for Android agent worker actions."""
from __future__ import annotations

import time
from typing import Annotated, Any, Callable, Literal, Optional

from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langchain_core.tools.base import InjectedToolCallId
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from actions import (
    do_click,
    do_click_vision,
    do_inspect_item,
    do_launch_app,
    do_scroll,
    do_type_text,
)
from device import AndroidDevice
from parsing import clean_text_for_match


class ExtractedItem(BaseModel):
    """Structured item extracted from screen to store in global_memory."""

    name: str = Field(description="Full item title as shown on screen")
    price: Optional[float] = Field(default=None, description="Numeric price without currency symbol, or null if absent")
    details: str = Field(default="", description="Key specs, seller, rating, or notes")


def _merge_items(
    memory: dict[str, dict[str, Any]],
    items: list[ExtractedItem],
    step: int,
) -> dict[str, dict[str, Any]]:
    """Upsert extracted items into global_memory copy using composite norm_name + price key."""
    updated = {k: dict(v) for k, v in memory.items()}
    for item in items:
        norm = clean_text_for_match(item.name)
        if not norm:
            continue
        details = item.details.strip()
        if item.price is None:
            # Avoid creating a duplicate "_noprice" entry if this item already exists with a real price
            prefix = f"{norm}_"
            existing_key = next((k for k in updated if k.startswith(prefix)), None)
            if existing_key is not None:
                existing = updated[existing_key]
                if len(details) > len(str(existing.get("details", "")).strip()):
                    existing["details"] = details
                existing.setdefault("step_found", step)
            else:
                updated[f"{norm}_noprice"] = {
                    "name": item.name.strip(),
                    "price": None,
                    "details": details,
                    "step_found": step,
                }
            continue

        price_key = str(int(item.price)) if item.price == int(item.price) else str(item.price)
        comp_key = f"{norm}_{price_key}"
        noprice_key = f"{norm}_noprice"
        inherited_step = step
        if noprice_key in updated and noprice_key != comp_key:
            old_np = updated.pop(noprice_key)
            inherited_step = old_np.get("step_found", step)
            if len(str(old_np.get("details", "")).strip()) > len(details):
                details = str(old_np["details"]).strip()

        existing = updated.get(comp_key)
        if existing:
            if len(details) > len(str(existing.get("details", "")).strip()):
                existing["details"] = details
            existing.setdefault("step_found", inherited_step)
        else:
            updated[comp_key] = {
                "name": item.name.strip(),
                "price": item.price,
                "details": details,
                "step_found": inherited_step,
            }
    return updated


def make_tools(
    android: Optional[AndroidDevice],
    on_notify: Optional[Callable[[str], None]] = None,
) -> list:
    """Create worker tools bound to the given AndroidDevice instance."""

    @tool
    def click(
        id: Annotated[int, Field(description="Numeric ID from XML MAP")],
        target_text: Annotated[str, Field(description="Label of the element")],
        elements: Annotated[list, InjectedState("elements")],
        el_map: Annotated[dict, InjectedState("el_map")],
    ) -> str:
        """Tap UI element by its red Set-of-Marks ID."""
        ok = do_click(android, {"id": id}, target_text, elements, el_map)
        if not ok:
            return (
                f"click FAILED to resolve (requested id={id}, text={target_text!r}). "
                "Nothing happened on screen — do not assume it succeeded, re-check the fresh XML MAP below."
            )
        return ""

    @tool
    def scroll(
        direction: Annotated[Literal["scroll_down", "scroll_up"], Field(description="Scroll direction")],
        multiplier: Annotated[int, Field(ge=1, le=5, description="How far to scroll (1 = normal, 2-5 = faster)")] = 1,
    ) -> str:
        """Scroll the screen up or down."""
        do_scroll(android, {"action": direction, "scroll_multiplier": multiplier})
        return ""

    @tool
    def click_vision(
        x: Annotated[float, Field(ge=0.0, le=1.0, description="Normalized X coordinate (0.0 left .. 1.0 right)")],
        y: Annotated[float, Field(ge=0.0, le=0.94, description="Normalized Y coordinate (0.0 top .. 0.94 bottom safe area)")],
    ) -> str:
        """Tap screen by normalized visual coordinates when element ID click fails or element is missing in XML."""
        ok = do_click_vision(android, {"x": x, "y": y})
        if not ok:
            return f"click_vision FAILED for coordinates (x={x}, y={y})."
        return ""

    @tool
    def launch_app(
        app_name: Annotated[str, Field(description="Android package name from installed_apps")],
        installed_apps: Annotated[list, InjectedState("installed_apps")],
        current_app: Annotated[str, InjectedState("app")],
    ) -> str:
        """Launch an Android app by its package name."""
        req = app_name.strip().lower()
        cur = (current_app or "").strip().lower()
        if req and cur and (req in cur or cur in req):
            return (
                f"launch_app FAILED: '{current_app}' is ALREADY open on screen! "
                "If this is the wrong tab or sub-screen (e.g. Ozon Bank inside Ozon), "
                "do NOT call launch_app again — tap a navigation tab/button in XML MAP or press 'back'."
            )
        do_launch_app(android, {"app_name": app_name}, installed_apps)
        return ""

    @tool
    def type_text(
        id: Annotated[int, Field(description="Numeric ID of the input field from XML MAP")],
        text: Annotated[str, Field(description="Text to type into the field")],
        target_text: Annotated[str, Field(description="Label or hint of the input field")],
        elements: Annotated[list, InjectedState("elements")],
        el_map: Annotated[dict, InjectedState("el_map")],
    ) -> str:
        """Focus an input field by ID/label and type text into it."""
        ok = do_type_text(android, {"id": id, "text": text}, target_text, elements, el_map)
        if not ok:
            return (
                f"type_text: input field NOT resolved (id={id}, text={target_text!r}) — "
                "keys were sent blindly."
            )
        return ""

    @tool
    def press_back() -> str:
        """Press the Android Back navigation button."""
        android.press_back()
        return ""

    @tool
    def wait(
        seconds: Annotated[int, Field(ge=1, le=5, description="Seconds to wait for screen to load")] = 2,
    ) -> str:
        """Wait for dynamic UI or loading spinner to finish."""
        time.sleep(seconds)
        return ""

    @tool
    def inspect_item(
        ids: Annotated[list[int], Field(min_length=1, description="List of element IDs of item cards to open and inspect")],
        elements: Annotated[list, InjectedState("elements")],
        el_map: Annotated[dict, InjectedState("el_map")],
        global_memory: Annotated[dict, InjectedState("global_memory")],
        step: Annotated[int, InjectedState("step")],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command:
        """Batch-open item cards by IDs, read full descriptions, and navigate back."""
        known_norm_names = {
            clean_text_for_match(item.get("name", ""))
            for item in global_memory.values()
        }
        result = do_inspect_item(android, {"ids": ids}, elements, el_map, known_norm_names, step)
        return Command(
            update={
                "inspection_result": result,
                "messages": [ToolMessage(content=result or "Inspection finished.", tool_call_id=tool_call_id)],
            }
        )

    @tool
    def save_items(
        items: Annotated[list[ExtractedItem], Field(min_length=1, description="New or updated items visible on screen to record in memory")],
        global_memory: Annotated[dict, InjectedState("global_memory")],
        step: Annotated[int, InjectedState("step")],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command:
        """Save or update observed products/items into persistent session memory."""
        updated = _merge_items(global_memory, items, step)
        return Command(
            update={
                "global_memory": updated,
                "messages": [
                    ToolMessage(
                        content=f"Saved {len(items)} item(s). Total in memory: {len(updated)}.",
                        tool_call_id=tool_call_id,
                    )
                ],
            }
        )

    @tool
    def subgoal_done(
        reason: Annotated[str, Field(description="Brief summary of what was accomplished for the current subgoal")],
    ) -> str:
        """Signal the planner that the current subgoal is completed."""
        return f"Subgoal completed: {reason}"

    @tool
    def notify_user(
        message: Annotated[str, Field(description="Short status update message to send to the user")],
    ) -> str:
        """Send a non-blocking status notification to the user without pausing."""
        if on_notify is not None:
            on_notify(message)
        if android is not None:
            android.notify(message)
        return ""

    @tool
    def ask_user(
        question: Annotated[str, Field(description="Clear question or confirmation prompt for the user")],
        user_notes: Annotated[list[str], InjectedState("user_notes")],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command:
        """Pause execution and ask the user a question or request confirmation before proceeding."""
        answer = interrupt({"type": "ask_user", "question": question})
        updated_notes = [*user_notes, f"Q: {question} -> User: {answer}"]
        return Command(
            update={
                "user_notes": updated_notes,
                "action_feedback": f"USER ANSWERED: {answer}",
                "messages": [ToolMessage(content=f"USER ANSWERED: {answer}", tool_call_id=tool_call_id)],
            }
        )

    return [
        click,
        scroll,
        click_vision,
        launch_app,
        type_text,
        press_back,
        wait,
        inspect_item,
        save_items,
        subgoal_done,
        notify_user,
        ask_user,
    ]


def build_tools_schema(tools: list) -> list[dict[str, Any]]:
    """Convert @tool functions into OpenAI function-calling JSON schemas."""
    return [convert_to_openai_tool(t) for t in tools]
