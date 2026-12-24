"""CLI entry point for running Automative Pixel."""
from __future__ import annotations

import time

from langgraph.checkpoint.memory import InMemorySaver

from ai_client import AIClient
from config import AI_BASE_URL, AI_MODEL_NAME, API_KEYS, MAX_STEPS
from device import initialize_system
from gateway import CLIGateway, run_with_gateway
from graph import build_graph, create_initial_state


def main() -> None:
    """Initialize system and start interactive goal prompt loop."""
    ai = AIClient(AI_BASE_URL, API_KEYS, AI_MODEL_NAME)
    android = initialize_system()
    installed_apps = android.installed_apps()
    gw = CLIGateway()
    live_app = build_graph(
        ai,
        android,
        on_report=gw.report,
        on_notify=gw.notify,
        checkpointer=InMemorySaver(),
    )
    while True:
        try:
            goal = input("\n[Goal] > ").strip()
            if goal.lower() in ("q", "exit"):
                break
            if goal:
                initial_state = create_initial_state(
                    goal=goal,
                    app=android.foreground_app(),
                    installed_apps=installed_apps,
                )
                config = {
                    "configurable": {"thread_id": f"cli-{int(time.time())}"},
                    "recursion_limit": MAX_STEPS * 4,
                }
                run_with_gateway(live_app, initial_state, config, gw)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    main()
