"""OpenAI-compatible client with API key rotation."""
from __future__ import annotations

import sys
import time
from typing import Any, Optional

from openai import OpenAI
from config import (
    ACTION_TEMPERATURE,
    AI_MAX_TOKENS,
    KEY_SWITCH_DELAY_SEC,
    QUOTA_EXHAUSTED_MARKERS,
    REPORTER_TEMPERATURE,
    RETRYABLE_ERROR_MARKERS,
    logger,
)
from parsing import parse_json_response
from prompts import AGENT_SYSTEM_PROMPT


class AIClient:
    """Manages AI completions across multiple API keys with automatic failover."""

    def __init__(self, base_url: str, api_keys: list[str], model: str) -> None:
        if not api_keys:
            logger.critical("No API keys provided. Set the AGENT_API_KEYS environment variable.")
            sys.exit(1)
        self._base_url = base_url
        self._keys = api_keys
        self._key_idx = 0
        self._model = model
        self._dead_keys: set[int] = set()  # Indices of keys with exhausted quota for this session
        self._client = OpenAI(base_url=base_url, api_key=self._keys[self._key_idx])

    def _switch_key(self) -> None:
        """Rotate to the next API key."""
        self._key_idx = (self._key_idx + 1) % len(self._keys)
        logger.warning("Switching API key to index %d...", self._key_idx)
        self._client = OpenAI(base_url=self._base_url, api_key=self._keys[self._key_idx])
        time.sleep(KEY_SWITCH_DELAY_SEC)

    @staticmethod
    def _is_retryable(error: Exception) -> bool:
        """Check if an API error is transient or retryable."""
        err_str = str(error).lower()
        return any(marker in err_str for marker in RETRYABLE_ERROR_MARKERS)
    
    @staticmethod
    def _is_quota_exhausted(error: Exception) -> bool:
        """Check if an API error indicates hard quota exhaustion."""
        err_str = str(error).lower()
        return any(marker in err_str for marker in QUOTA_EXHAUSTED_MARKERS)

    def _complete(self, messages: list[dict[str, Any]], temperature: float) -> Optional[str]:
        """Execute chat completion with automatic key rotation and retry logic."""
        if len(self._dead_keys) >= len(self._keys):
            logger.error("All API keys marked as exhausted in this session.")
            return None
        checked = 0
        while checked < len(self._keys):
            if self._key_idx in self._dead_keys:
                self._switch_key()
                checked += 1
                continue
            try:
                res = self._client.chat.completions.create(
                    model=self._model, messages=messages, temperature=temperature,
                    max_tokens=AI_MAX_TOKENS,
                )
                content = res.choices[0].message.content.strip()
                # Rotate key proactively after each call to distribute load
                self._switch_key()
                return content
            except Exception as e:  # noqa: BLE001
                if self._is_retryable(e):
                    if self._is_quota_exhausted(e):
                        logger.warning("Key %d quota exhausted — marking inactive for session", self._key_idx)
                        self._dead_keys.add(self._key_idx)
                    else:
                        logger.error("Transient error on key %d, rotating: %s", self._key_idx, e)
                    self._switch_key()
                    checked += 1
                else:
                    logger.exception("AI ERROR")
                    self._switch_key()
                    return None
        # All keys attempted and failed
        logger.error("ALL AVAILABLE API KEYS EXHAUSTED.")
        return None

    def ask_action(self, prompt: str, b64_image: str) -> Optional[dict[str, Any]]:
        """Query VLM action agent with prompt and annotated screenshot."""
        messages = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
                ],
            },
        ]
        raw = self._complete(messages, ACTION_TEMPERATURE)
        return parse_json_response(raw) if raw else None

    def ask_report(self, prompt: str) -> str:
        """Generate final strategic summary report."""
        raw = self._complete([{"role": "user", "content": prompt}], REPORTER_TEMPERATURE)
        return raw if raw else "Task finished, report failed due to API error."
