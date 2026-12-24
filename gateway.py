"""Unified user interaction gateway (CLI now; Telegram / FastAPI WebSocket later)."""
from __future__ import annotations

import threading
from typing import Any, Optional, Protocol

from langgraph.types import Command


class UserGateway(Protocol):
    """Single transport-agnostic interface for agent <-> user communication."""

    def notify(self, message: str) -> None:
        """Deliver a non-blocking progress update."""

    def report(self, text: str) -> None:
        """Deliver the final task summary report."""

    def handle_interrupt(self, payload: dict[str, Any]) -> str:
        """Prompt the user on an interrupt payload and return the resume response."""


class CLIGateway:
    """Terminal implementation of UserGateway for local ADB runs."""

    def notify(self, message: str) -> None:
        print(f"\n[NOTIFY] {message}\n")

    def report(self, text: str) -> None:
        print(f"\n[FINAL REPORT]\n{text}\n")

    def handle_interrupt(self, payload: dict[str, Any]) -> str:
        kind = payload.get("type", "interrupt")
        if kind == "guardrail":
            print("\n⚠️  GUARDRAIL TRIGGERED")
            print(f"   App:    {payload.get('app')}")
            print(f"   Tool:   {payload.get('tool')}")
            print(f"   Target: {payload.get('target')}")
            print(f"   Reason: {payload.get('reason')}")
        else:
            question = payload.get("question") or str(payload)
            print(f"\n❓ AGENT ASKS: {question}")

        options = payload.get("options")
        if options:
            normalized = [
                (str(opt["id"]), str(opt.get("label", opt["id"])))
                if isinstance(opt, dict)
                else (str(opt), str(opt))
                for opt in options
            ]
            for idx, (opt_id, opt_label) in enumerate(normalized, start=1):
                print(f"   [{idx}] {opt_label}")
            raw = input("Select option [1/2]: ").strip().lower()
            valid_ids = {opt_id.lower(): opt_id for opt_id, _ in normalized}
            if raw.isdigit():
                pos = int(raw) - 1
                if 0 <= pos < len(normalized):
                    return normalized[pos][0]
            if raw in valid_ids:
                return valid_ids[raw]
            return "reject"

        return input("Your answer: ").strip()


def run_with_gateway(
    graph: Any,
    initial_state: dict[str, Any],
    config: dict[str, Any],
    gateway: UserGateway,
    stop_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """Run a compiled LangGraph app and transparently resolve interrupt() pauses via gateway."""
    result = graph.invoke(initial_state, config=config)
    while result.get("__interrupt__"):
        if stop_event is not None and stop_event.is_set():
            break
        interrupt_obj = result["__interrupt__"][0]
        payload = interrupt_obj.value if isinstance(interrupt_obj.value, dict) else {"question": str(interrupt_obj.value)}
        user_reply = gateway.handle_interrupt(payload)
        if stop_event is not None and stop_event.is_set():
            break
        result = graph.invoke(Command(resume=user_reply), config=config)
    return result
