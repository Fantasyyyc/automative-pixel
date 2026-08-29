"""CLI entry point for running Automative Pixel."""
from __future__ import annotations

from agent import run_agent
from ai_client import AIClient
from config import AI_BASE_URL, AI_MODEL_NAME, API_KEYS
from device import initialize_system


def main() -> None:
    """Initialize system and start interactive goal prompt loop."""
    ai = AIClient(AI_BASE_URL, API_KEYS, AI_MODEL_NAME)
    android = initialize_system()
    installed_apps = android.installed_apps()
    while True:
        try:
            goal = input("\n[Goal] > ").strip()
            if goal.lower() in ("q", "exit"):
                break
            if goal:
                run_agent(ai, android, goal, installed_apps)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    main()
