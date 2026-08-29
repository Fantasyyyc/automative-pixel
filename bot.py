"""Telegram bot interface for running Automative Pixel tasks asynchronously."""
from __future__ import annotations

import asyncio
import threading

from telegram import BotCommand, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from agent import run_agent
from ai_client import AIClient
from config import (
    AI_BASE_URL,
    AI_MODEL_NAME,
    API_KEYS,
    TELEGRAM_ALLOWED_USER_ID,
    TELEGRAM_BOT_TOKEN,
    logger,
)
from device import initialize_system

# Global reporter style configuration
_state = {"reporter_style": ""}

# Shutdown signal for active agent worker threads
_stop_event = threading.Event()


def _is_allowed(update: Update) -> bool:
    """Verify sender user ID against whitelist."""
    ok = update.effective_user is not None and update.effective_user.id == TELEGRAM_ALLOWED_USER_ID
    if not ok:
        who = update.effective_user.id if update.effective_user else "unknown"
        logger.warning("Sender %s not in whitelist — ignoring", who)
    return ok


async def handle_style(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Update custom reporter tone style."""
    if not _is_allowed(update):
        return
    new_style = " ".join(context.args) if context.args else ""
    _state["reporter_style"] = new_style
    await update.message.reply_text(
        f"Reporter style updated: {new_style!r}" if new_style else "Reporter style reset to default."
    )


async def handle_goal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle incoming goal and dispatch agent execution in a background thread."""
    if not _is_allowed(update):
        return

    goal = update.message.text.strip()
    await update.message.reply_text(f"Task received: {goal}")

    ai: AIClient = context.bot_data["ai"]
    android = context.bot_data["android"]
    installed_apps = context.bot_data["installed_apps"]

    loop = asyncio.get_running_loop()

    async def send_report(text: str) -> None:
        await update.message.reply_text(text)

    def on_report(text: str) -> None:
        # Thread-safe callback to send report back through asyncio event loop
        asyncio.run_coroutine_threadsafe(send_report(text), loop)

    # Run agent in a daemon thread to allow unblocked shutdown on exit
    thread = threading.Thread(
        target=run_agent,
        args=(ai, android, goal, installed_apps),
        kwargs={
            "reporter_style": _state["reporter_style"],
            "on_report": on_report,
            "stop_event": _stop_event,
        },
        daemon=True,
    )
    thread.start()


async def _post_shutdown(application: Application) -> None:
    """Signal worker threads to stop on application shutdown."""
    _stop_event.set()


async def _post_init(application: Application) -> None:
    """Register bot commands in Telegram UI."""
    await application.bot.set_my_commands([
        BotCommand("style", "Set reporter style"),
    ])


def main() -> None:
    """Start Telegram bot application."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_ALLOWED_USER_ID:
        logger.critical(
            "Set AGENT_TELEGRAM_TOKEN and AGENT_TELEGRAM_USER_ID before starting the bot."
        )
        raise SystemExit(1)

    ai = AIClient(AI_BASE_URL, API_KEYS, AI_MODEL_NAME)
    android = initialize_system()
    installed_apps = android.installed_apps()

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(_post_init).post_shutdown(_post_shutdown).build()
    app.bot_data.update(ai=ai, android=android, installed_apps=installed_apps)
    app.add_handler(CommandHandler("style", handle_style))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_goal))

    logger.info("Telegram bot started, waiting for tasks...")
    app.run_polling()


if __name__ == "__main__":
    main()
