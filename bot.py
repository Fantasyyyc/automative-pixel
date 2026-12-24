"""Telegram bot interface for running Automative Pixel LangGraph tasks."""
from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Any, Optional

from langgraph.checkpoint.memory import InMemorySaver
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ai_client import AIClient
from config import (
    AI_BASE_URL,
    AI_MODEL_NAME,
    API_KEYS,
    MAX_STEPS,
    TELEGRAM_ALLOWED_USER_ID,
    TELEGRAM_BOT_TOKEN,
    logger,
)
from device import initialize_system
from gateway import run_with_gateway
from graph import build_graph, create_initial_state

# Localized UI labels live in the client layer, not in guardrails/graph core
OPTION_LABELS: dict[str, str] = {
    "approve": "✅ Approve",
    "reject": "❌ Reject",
}

# Global session state shared between Telegram handlers and the worker thread
_state: dict[str, Any] = {
    "reporter_style": "",
    "active_thread": None,
    "user_inbox": None,
    "stop_event": threading.Event(),
    "pending_lock": threading.Lock(),
    "pending_interrupt": None,  # {"kind": str, "event": threading.Event, "reply": Optional[str], "options": list}
}


def _is_allowed(update: Update) -> bool:
    """Verify sender user ID against whitelist."""
    ok = update.effective_user is not None and update.effective_user.id == TELEGRAM_ALLOWED_USER_ID
    if not ok:
        who = update.effective_user.id if update.effective_user else "unknown"
        logger.warning("Sender %s not in whitelist — ignoring", who)
    return ok


def _is_running() -> bool:
    thread: Optional[threading.Thread] = _state["active_thread"]
    return thread is not None and thread.is_alive()


class TelegramGateway:
    """Telegram implementation of UserGateway with inline buttons for guardrail choices."""

    def __init__(
        self,
        bot: Any,
        chat_id: int,
        loop: asyncio.AbstractEventLoop,
        stop_event: threading.Event,
    ) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._loop = loop
        self._stop_event = stop_event

    def _send(self, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> None:
        fut = asyncio.run_coroutine_threadsafe(
            self._bot.send_message(chat_id=self._chat_id, text=text, reply_markup=reply_markup),
            self._loop,
        )
        try:
            fut.result(timeout=15)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to send Telegram message")

    def notify(self, message: str) -> None:
        self._send(f"ℹ️ {message}")

    def report(self, text: str) -> None:
        self._send(text)

    def handle_interrupt(self, payload: dict[str, Any]) -> str:
        kind = str(payload.get("type", "interrupt"))
        options = payload.get("options") or []
        reply_event = threading.Event()
        pending: dict[str, Any] = {
            "kind": kind,
            "event": reply_event,
            "reply": None,
            "options": options,
        }

        with _state["pending_lock"]:
            _state["pending_interrupt"] = pending

        try:
            if options:
                text = (
                    "⚠️ GUARDRAIL: confirmation required\n"
                    f"App: {payload.get('app')}\n"
                    f"Tool: {payload.get('tool')}\n"
                    f"Target: {payload.get('target')}\n"
                    f"Reason: {payload.get('reason')}"
                )
                keyboard = InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton(
                            OPTION_LABELS.get(str(opt), str(opt)),
                            callback_data=f"guardrail:{opt}",
                        )
                        for opt in options
                    ]
                ])
                self._send(text, reply_markup=keyboard)
            else:
                question = payload.get("question") or str(payload)
                self._send(f"❓ Agent asks:\n{question}\n\nReply with a text message.")

            while not reply_event.wait(timeout=0.5):
                if self._stop_event.is_set():
                    return "reject"
            return str(pending["reply"] if pending["reply"] is not None else "reject")
        finally:
            with _state["pending_lock"]:
                if _state["pending_interrupt"] is pending:
                    _state["pending_interrupt"] = None


async def handle_style(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Update custom reporter tone style."""
    if not _is_allowed(update):
        return
    new_style = " ".join(context.args) if context.args else ""
    _state["reporter_style"] = new_style
    await update.message.reply_text(
        f"Reporter style updated: {new_style!r}" if new_style else "Reporter style reset to default."
    )


async def handle_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stop active agent task and unblock any waiting interrupt."""
    if not _is_allowed(update):
        return
    stop_event: threading.Event = _state["stop_event"]
    stop_event.set()
    with _state["pending_lock"]:
        pending = _state["pending_interrupt"]
        if pending is not None:
            pending["reply"] = "reject"
            pending["event"].set()
    await update.message.reply_text("🛑 Stop signal sent.")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle inline button press for guardrail approve/reject decisions."""
    if not _is_allowed(update):
        return
    query = update.callback_query
    if query is None or not query.data:
        return
    await query.answer()

    choice = query.data.split(":", 1)[1].strip() if ":" in query.data else "reject"
    with _state["pending_lock"]:
        pending = _state["pending_interrupt"]
        if pending is None or not pending.get("options"):
            await query.edit_message_reply_markup(reply_markup=None)
            return
        labels = {str(o): OPTION_LABELS.get(str(o), str(o)) for o in pending["options"]}
        if choice not in labels:
            return
        pending["reply"] = choice
        pending["event"].set()

    chosen_label = labels.get(choice, choice)
    orig_text = query.message.text if query.message else ""
    await query.edit_message_text(f"{orig_text}\n\nChoice: {chosen_label}")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route incoming text: ask_user reply, guardrail button hint, live correction, or new task."""
    if not _is_allowed(update):
        return

    text = update.message.text.strip()
    if not text:
        return

    if _is_running():
        with _state["pending_lock"]:
            pending = _state["pending_interrupt"]
            if pending is not None:
                if pending.get("options"):
                    await update.message.reply_text("⬆️ Please tap one of the buttons above.")
                    return
                pending["reply"] = text
                pending["event"].set()
                await update.message.reply_text("✅ Answer sent to agent.")
                return

        inbox: Optional[queue.Queue[str]] = _state["user_inbox"]
        if inbox is not None:
            inbox.put(text)
            await update.message.reply_text("📩 Live note queued — planner will see it on the next step.")
        return

    await update.message.reply_text(f"Task received: {text}")

    ai: AIClient = context.bot_data["ai"]
    android = context.bot_data["android"]
    installed_apps = context.bot_data["installed_apps"]
    loop = asyncio.get_running_loop()
    user_id = update.effective_user.id
    user_style = _state["reporter_style"]

    stop_event = threading.Event()
    user_inbox: queue.Queue[str] = queue.Queue()
    _state["stop_event"] = stop_event
    _state["user_inbox"] = user_inbox

    gw = TelegramGateway(context.bot, update.effective_chat.id, loop, stop_event)
    live_app = build_graph(
        ai,
        android,
        on_report=gw.report,
        on_notify=gw.notify,
        checkpointer=InMemorySaver(),
        user_inbox=user_inbox,
        stop_event=stop_event,
    )
    thread_id = f"tg-{user_id}-{int(time.time())}"
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": MAX_STEPS * 4}

    def _run_task() -> None:
        try:
            initial_state = create_initial_state(
                goal=text,
                app=android.foreground_app(),
                installed_apps=installed_apps,
                reporter_style=user_style,
            )
            run_with_gateway(live_app, initial_state, config, gw, stop_event=stop_event)
        except Exception:  # noqa: BLE001
            logger.exception("Telegram agent task failed")
            gw.notify("Task failed with an error — check local logs.")

    thread = threading.Thread(target=_run_task, daemon=True)
    _state["active_thread"] = thread
    thread.start()


async def _post_shutdown(application: Application) -> None:
    """Signal worker threads to stop on application shutdown."""
    _state["stop_event"].set()
    with _state["pending_lock"]:
        pending = _state["pending_interrupt"]
        if pending is not None:
            pending["reply"] = "reject"
            pending["event"].set()


async def _post_init(application: Application) -> None:
    """Register bot commands in Telegram UI."""
    await application.bot.set_my_commands([
        BotCommand("style", "Set reporter style"),
        BotCommand("stop", "Stop active task"),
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
    app.add_handler(CommandHandler("stop", handle_stop))
    app.add_handler(CallbackQueryHandler(handle_callback, pattern=r"^guardrail:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    logger.info("Telegram bot started, waiting for tasks...")
    app.run_polling()


if __name__ == "__main__":
    main()
