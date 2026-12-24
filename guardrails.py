"""L1 deterministic guardrails for intercepting sensitive UI actions before execution."""
from __future__ import annotations

import math
from typing import Any, Optional

# Language-independent Android package substrings (banking, payments, installers)
SENSITIVE_PACKAGE_KEYWORDS: tuple[str, ...] = (
    "packageinstaller",
    "sberbank",
    "tinkoff",
    "tbank",
    "vtb",
    "alfabank",
    "raiffeisen",
    "revolut",
    "paypal",
    "wallet",
    "gpay",
    "ozon.bank",
)

# RU + EN high-risk action label substrings (payments, orders, credit, deletion)
DANGEROUS_TEXT_PATTERNS: tuple[str, ...] = (
    # Russian
    "оплат",
    "к оформлению",
    "перейти к оформлению",
    "оформить",
    "подтвердить заказ",
    "купить сейчас",
    "перевести",
    "кредит",
    "удалить",
    "сбросить",
    # English
    "pay now",
    "checkout",
    "place order",
    "confirm order",
    "buy now",
    "transfer",
    "credit card",
    "apply for loan",
    "delete",
    "uninstall",
    "factory reset",
)

INTERACTIVE_TOOLS: frozenset[str] = frozenset({"click", "click_vision", "type_text", "launch_app"})

GUARDRAIL_OPTIONS: list[str] = ["approve", "reject"]


def _element_label(el: Optional[dict[str, Any]]) -> str:
    if not el:
        return ""
    return f"{el.get('text', '')} {el.get('desc', '')}".strip()


def _find_nearest_element(
    x: float,
    y: float,
    elements: list[dict[str, Any]],
    max_dist: float = 0.10,
) -> Optional[dict[str, Any]]:
    """Find the closest UI element to normalized (x, y) coordinates for click_vision checks."""
    best_el: Optional[dict[str, Any]] = None
    best_d = max_dist
    for el in elements:
        cx = el.get("cx")
        cy = el.get("cy")
        if cx is None or cy is None:
            continue
        d = math.hypot(float(cx) - x, float(cy) - y)
        if d <= best_d and _element_label(el):
            best_d = d
            best_el = el
    return best_el


def _match_keyword(text: str, patterns: tuple[str, ...]) -> Optional[str]:
    low = text.lower()
    for pat in patterns:
        if pat in low:
            return pat
    return None


def check_guardrail(
    tool_calls: list[dict[str, Any]],
    app: str,
    elements: list[dict[str, Any]],
    el_map: dict[int, dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Inspect planned tool calls and return an interrupt payload if confirmation is required."""
    cur_app = (app or "").strip()

    for tc in tool_calls:
        name = tc.get("name", "")
        args = tc.get("args") or {}
        if name not in INTERACTIVE_TOOLS:
            continue

        # 1. Check sensitive package (current foreground app or launch_app target)
        target_pkg = str(args.get("app_name", "")) if name == "launch_app" else cur_app
        pkg_hit = _match_keyword(target_pkg, SENSITIVE_PACKAGE_KEYWORDS)
        if pkg_hit:
            return {
                "type": "guardrail",
                "tool": name,
                "app": target_pkg,
                "target": str(args),
                "reason": f"Sensitive package '{target_pkg}' (matched '{pkg_hit}')",
                "options": GUARDRAIL_OPTIONS,
            }

        # 2. Collect text of the element being clicked/typed into
        candidate_texts: list[str] = []
        if args.get("target_text"):
            candidate_texts.append(str(args["target_text"]))

        if name in ("click", "type_text") and "id" in args:
            try:
                el = el_map.get(int(args["id"]))
            except (TypeError, ValueError):
                el = None
            lbl = _element_label(el)
            if lbl:
                candidate_texts.append(lbl)
        elif name == "click_vision" and "x" in args and "y" in args:
            try:
                near = _find_nearest_element(float(args["x"]), float(args["y"]), elements)
            except (TypeError, ValueError):
                near = None
            lbl = _element_label(near)
            if lbl:
                candidate_texts.append(lbl)

        combined = " | ".join(candidate_texts)
        text_hit = _match_keyword(combined, DANGEROUS_TEXT_PATTERNS)
        if text_hit:
            return {
                "type": "guardrail",
                "tool": name,
                "app": cur_app,
                "target": combined or str(args),
                "reason": f"Dangerous action text matched '{text_hit}' on '{combined}'",
                "options": GUARDRAIL_OPTIONS,
            }

    return None
