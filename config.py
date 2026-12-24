from __future__ import annotations

import logging
import os

from dotenv import load_dotenv

load_dotenv()

# Connection settings: "usb" | "wifi"
CONNECTION_TYPE = os.environ.get("AGENT_CONNECTION_TYPE", "usb")
WIFI_TARGET = os.environ.get("AGENT_WIFI_TARGET", "192.168.0.100")

# AI API configuration
AI_BASE_URL = os.environ.get("AGENT_BASE_URL", "https://api.openai.com/v1")
AI_MODEL_NAME = os.environ.get("AGENT_MODEL_NAME", "gpt-4o")

API_KEYS: list[str] = [
    k.strip() for k in os.environ.get("AGENT_API_KEYS", "").split(",") if k.strip()
]

# Execution limits & timing delays
MAX_STEPS = 55
MAX_PLANNER_QUESTIONS = int(os.environ.get("AGENT_MAX_PLANNER_QUESTIONS", "3"))
INSPECT_ITEM_WAIT_SEC = 0.5       # Delay after clicking item before XML inspection
LAUNCH_APP_WAIT_SEC = 0.7         # Cold start settle delay for apps
INSPECT_SWIPE_AMOUNT_REL = 0.70   # Relative swipe distance to reveal product details
INSPECT_TEXT_MAX_LEN = 1800       # Max harvested text length per inspected card
KEY_SWITCH_DELAY_SEC = 0.2        # Delay between API key rotations
STEP_SETTLE_WAIT_SEC = 0.5        # Settle delay before screenshot/XML capture

# Device & UI processing parameters
HISTORY_MAXLEN = 8
DEVICE_WAIT_TIMEOUT = 0.5
SCREENSHOT_MAX_SIDE = 1024
SCREENSHOT_JPEG_QUALITY = 65
MARK_FONT_SIZE = 16
MIN_ELEMENT_REL_SIZE = 0.003
SCROLL_TOP_REL = 0.35
SCROLL_BOTTOM_REL = 0.78
SCROLL_DURATION_SEC = 0.18
SCROLL_PAUSE_SEC = 0.15
TYPE_FOCUS_PAUSE_SEC = 0.15
TYPE_SUBMIT_PAUSE_SEC = 0.2

# Model inference parameters
ACTION_TEMPERATURE = 0.0
PLANNER_TEMPERATURE = 0.2
REPORTER_TEMPERATURE = 0.5
AI_MAX_TOKENS = 2500
PLANNER_MAX_TOKENS = 4000
# Reasoning control for Chat Completions (e.g. deepseek-flash):
# "none" (thinking disabled), "low", "medium", "high", "max", or "" (provider default)
ACTION_REASONING_EFFORT = os.environ.get("AGENT_ACTION_REASONING", "low")
PLANNER_REASONING_EFFORT = os.environ.get("AGENT_PLANNER_REASONING", "medium")
REPORTER_REASONING_EFFORT = os.environ.get("AGENT_REPORTER_REASONING", "medium")

# Error classification markers
RETRYABLE_ERROR_MARKERS = ("401", "403", "429", "limit", "quota", "timed out", "unauthorized")
QUOTA_EXHAUSTED_MARKERS = ("429", "quota", "daily")

# Telegram bot settings
TELEGRAM_BOT_TOKEN = os.environ.get("AGENT_TELEGRAM_TOKEN", "")
TELEGRAM_ALLOWED_USER_ID = int(os.environ.get("AGENT_TELEGRAM_USER_ID", "0"))

# Logger configuration
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("AutomativePixel")

# Suppress verbose transport-level HTTP request logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
