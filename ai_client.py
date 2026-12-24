"""OpenAI-compatible client with API key rotation."""
from __future__ import annotations

import json
import sys
import time
from typing import Any, Optional

from openai import OpenAI
from config import (
    ACTION_REASONING_EFFORT,
    ACTION_TEMPERATURE,
    AI_MAX_TOKENS,
    KEY_SWITCH_DELAY_SEC,
    PLANNER_MAX_TOKENS,
    PLANNER_REASONING_EFFORT,
    PLANNER_TEMPERATURE,
    QUOTA_EXHAUSTED_MARKERS,
    REPORTER_REASONING_EFFORT,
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

    def _complete(
        self,
        messages: list[dict[str, Any]],
        temperature: float,
        reasoning_effort: str = "",
        max_tokens: Optional[int] = None,
    ) -> Optional[str]:
        """Execute chat completion with automatic key rotation and retry logic."""
        if len(self._dead_keys) >= len(self._keys):
            logger.error("All API keys marked as exhausted in this session.")
            return None
        extra_kwargs: dict[str, Any] = {}
        effort = (reasoning_effort or "").strip().lower()
        if effort in ("none", "disabled", "off"):
            extra_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        elif effort:
            extra_kwargs["reasoning_effort"] = effort
            extra_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

        checked = 0
        while checked < len(self._keys):
            if self._key_idx in self._dead_keys:
                self._switch_key()
                checked += 1
                continue
            try:
                res = self._client.chat.completions.create(
                    model=self._model, messages=messages, temperature=temperature,
                    max_tokens=max_tokens or AI_MAX_TOKENS, **extra_kwargs,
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

    def ask_action(
        self,
        prompt: str,
        b64_image: str,
        reasoning_effort: Optional[str] = None,
        system_prompt: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Query VLM action agent with prompt and annotated screenshot."""
        messages = [
            {"role": "system", "content": system_prompt or AGENT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
                ],
            },
        ]
        effort = ACTION_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
        raw = self._complete(messages, ACTION_TEMPERATURE, reasoning_effort=effort)
        return parse_json_response(raw) if raw else None

    def ask_plan(
        self,
        system_prompt: str,
        user_prompt: str,
        b64_image: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Query strategic planner (high reasoning) to set or update the current subgoal."""
        if b64_image:
            user_content: Any = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
            ]
        else:
            user_content = user_prompt

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        effort = PLANNER_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
        raw = self._complete(
            messages,
            PLANNER_TEMPERATURE,
            reasoning_effort=effort,
            max_tokens=PLANNER_MAX_TOKENS,
        )
        return parse_json_response(raw) if raw else None

    def ask_report(self, prompt: str, reasoning_effort: Optional[str] = None) -> str:
        """Generate final strategic summary report."""
        effort = REPORTER_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
        raw = self._complete(
            [{"role": "user", "content": prompt}],
            REPORTER_TEMPERATURE,
            reasoning_effort=effort,
        )
        return raw if raw else "Task finished, report failed due to API error."

    def ask_tools(
        self,
        prompt: str,
        b64_image: str,
        tools_schema: list[dict[str, Any]],
        system_prompt: str,
        reasoning_effort: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Query VLM worker using native function/tool calling."""
        if len(self._dead_keys) >= len(self._keys):
            logger.error("All API keys marked as exhausted in this session.")
            return None

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
                ],
            },
        ]

        extra_kwargs: dict[str, Any] = {}
        effort = (ACTION_REASONING_EFFORT if reasoning_effort is None else reasoning_effort).strip().lower()
        if effort in ("none", "disabled", "off"):
            extra_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        elif effort:
            extra_kwargs["reasoning_effort"] = effort
            extra_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

        checked = 0
        while checked < len(self._keys):
            if self._key_idx in self._dead_keys:
                self._switch_key()
                checked += 1
                continue
            try:
                res = self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,
                    tools=tools_schema,
                    tool_choice="required",
                    temperature=ACTION_TEMPERATURE,
                    max_tokens=AI_MAX_TOKENS,
                    **extra_kwargs,
                )
                msg = res.choices[0].message
                content = (msg.content or "").strip()
                reasoning = (getattr(msg, "reasoning_content", None) or "").strip()
                parsed_calls: list[dict[str, Any]] = []
                for tc in msg.tool_calls or []:
                    raw_args = tc.function.arguments or "{}"
                    try:
                        args = json.loads(raw_args)
                    except json.JSONDecodeError as je:
                        logger.warning("Failed to parse tool arguments for %s: %s (%r)", tc.function.name, je, raw_args)
                        args = {}
                    parsed_calls.append({"id": tc.id, "name": tc.function.name, "args": args})
                self._switch_key()
                if not parsed_calls:
                    logger.warning("ask_tools returned no tool_calls (content=%r)", content)
                    return None
                return {"content": content, "reasoning": reasoning, "tool_calls": parsed_calls}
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

        logger.error("ALL AVAILABLE API KEYS EXHAUSTED.")
        return None
