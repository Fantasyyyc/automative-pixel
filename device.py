"""Android device abstraction and UI hierarchy parsing over uiautomator2."""
from __future__ import annotations

import base64
import io
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any

import uiautomator2 as u2
from PIL import Image, ImageDraw, ImageFont

from config import (
    CONNECTION_TYPE,
    DEVICE_WAIT_TIMEOUT,
    INSPECT_TEXT_MAX_LEN,
    MARK_FONT_SIZE,
    MIN_ELEMENT_REL_SIZE,
    SCREENSHOT_JPEG_QUALITY,
    SCREENSHOT_MAX_SIDE,
    SCROLL_BOTTOM_REL,
    SCROLL_DURATION_SEC,
    SCROLL_PAUSE_SEC,
    SCROLL_TOP_REL,
    TYPE_SUBMIT_PAUSE_SEC,
    WIFI_TARGET,
    logger,
)
from parsing import clean_text_for_match


class AndroidDevice:
    """Manages Android device connection and coordinate transformations."""

    def __init__(self, device: u2.Device, sw: int, sh: int) -> None:
        self.device = device
        self.sw = sw
        self.sh = sh

    def click_rel(self, x_rel: float, y_rel: float) -> None:
        """Click on screen using relative coordinates (0..1)."""
        self.device.click(x_rel * self.sw, y_rel * self.sh)

    def click_by_id(self, el_map: dict[int, dict[str, Any]], tid: int) -> bool:
        """Click an element using its numeric ID from element map."""
        if tid == -1 or tid not in el_map:
            return False
        self.click_rel(el_map[tid]["x"], el_map[tid]["y"])
        return True

    def swipe_rel(self, x1: float, y1: float, x2: float, y2: float, duration: float) -> None:
        """Perform relative swipe gesture between two points."""
        self.device.swipe(x1 * self.sw, y1 * self.sh, x2 * self.sw, y2 * self.sh, duration)

    def scroll(self, direction: str, multiplier: int) -> None:
        """Scroll vertically in the specified direction."""
        multiplier = max(1, multiplier)
        for i in range(multiplier):
            if direction == "scroll_down":
                self.swipe_rel(0.5, SCROLL_BOTTOM_REL, 0.5, SCROLL_TOP_REL, SCROLL_DURATION_SEC)
            else:
                self.swipe_rel(0.5, SCROLL_TOP_REL, 0.5, SCROLL_BOTTOM_REL, SCROLL_DURATION_SEC)
            if i < multiplier - 1:
                time.sleep(SCROLL_PAUSE_SEC)

    def press_back(self) -> None:
        """Send back button event."""
        self.device.press("back")

    def clear_focused_text(self) -> None:
        """Completely clear any existing text in the currently focused input field."""
        try:
            self.device.clear_text()
        except Exception as e:  # noqa: BLE001
            logger.debug("clear_text via u2 failed: %s", e)
        try:
            # Fallback: select all (Ctrl+A) and backspace
            self.device.shell("input keyevent --meta 113 29")  # Ctrl+A
            self.device.shell("input keyevent 67")             # KEYCODE_DEL
        except Exception as e:  # noqa: BLE001
            logger.debug("clear fallback keyevents failed: %s", e)

    def type_raw(self, text: str, clear: bool = True) -> None:
        """Clear focused input field and send raw text, then trigger search/submit."""
        try:
            self.device.set_input_ime(True)
        except Exception as e:  # noqa: BLE001
            logger.debug("set_input_ime failed: %s", e)

        if clear:
            self.clear_focused_text()
            time.sleep(0.1)

        try:
            self.device.send_keys(text, clear=clear)
        except Exception:  # noqa: BLE001
            logger.exception("send_keys failed")
        time.sleep(TYPE_SUBMIT_PAUSE_SEC)
        try:
            self.device.send_action("search")
        except Exception as e:  # noqa: BLE001
            logger.debug("send_action('search') failed: %s", e)
        try:
            self.device.shell("input keyevent 66")  # KEYCODE_ENTER
        except Exception as e:  # noqa: BLE001
            logger.debug("keyevent 66 failed: %s", e)

    def launch_app(self, package: str) -> None:
        """Launch app by Android package name."""
        try:
            self.device.app_start(package, wait=True)
        except Exception:  # noqa: BLE001
            logger.exception("App start failed")

    def foreground_app(self) -> str:
        """Get the package name of the currently focused app."""
        try:
            return self.device.app_current()["package"]
        except Exception:  # noqa: BLE001
            logger.exception("Failed to get foreground app")
            return "Unknown"

    def installed_apps(self) -> list[str]:
        """List third-party installed packages."""
        try:
            out = self.device.shell("pm list packages -3").output
            return [line.replace("package:", "").strip() for line in out.split("\n") if line.strip()]
        except Exception:  # noqa: BLE001
            logger.exception("Failed to list packages")
            return []

    def notify(self, text: str) -> None:
        """Post a status bar notification on the device."""
        logger.info("Sending report to status bar...")
        try:
            self.device.shell(["cmd", "notification", "post", "-S", "bigtext",
                                "-t", "Anarchy Core", "Report", text])
        except Exception:  # noqa: BLE001
            logger.exception("Notification failed")

    def screenshot_with_marks(self, elements: list[dict[str, Any]]) -> str:
        """Capture screenshot with Set-of-Marks element IDs, returning base64 JPEG."""
        img = self.device.screenshot()
        w, h = img.size
        scale = SCREENSHOT_MAX_SIDE / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", MARK_FONT_SIZE)
        except OSError:
            font = ImageFont.load_default()

        rw, rh = img.size
        for el in elements:
            # Draw labels only for clickable elements to keep image legible
            if not el.get("clickable"):
                continue
            cx, cy = el["cx"] * rw, el["cy"] * rh
            draw.rectangle([cx - 14, cy - 12, cx + 14, cy + 12], fill="green")
            draw.text((cx - 10, cy - 10), str(el["id"]), fill="white", font=font)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=SCREENSHOT_JPEG_QUALITY)
        return base64.b64encode(buf.getvalue()).decode("utf-8")

    def inspect_card_text(self, debug_prefix: str | None = None) -> str:
        """Extract full card text before and after scrolling to capture hidden specifications."""
        before_chunks: list[str] = []
        after_chunks: list[str] = []
        seen: set[str] = set()

        def _harvest(target: list[str], tag: str) -> None:
            try:
                xml_data = self.device.dump_hierarchy(compressed=True)
            except Exception:  # noqa: BLE001
                logger.exception("inspect_card_text: dump_hierarchy failed (%s)", tag)
                return

            if debug_prefix:
                try:
                    import os

                    os.makedirs("debug_dumps", exist_ok=True)
                    with open(f"debug_dumps/{debug_prefix}_{tag}.xml", "w", encoding="utf-8") as f:
                        f.write(xml_data)
                except Exception:  # noqa: BLE001
                    logger.exception("inspect_card_text: failed to save debug XML (%s)", tag)

            try:
                root = ET.fromstring(xml_data.encode("utf-8", errors="ignore"))
            except ET.ParseError:
                logger.exception("inspect_card_text: XML parse FATAL (%s)", tag)
                return

            for el in root.iter():
                for piece in (el.attrib.get("text", "").strip(), el.attrib.get("content-desc", "").strip()):
                    if piece and piece not in seen:
                        seen.add(piece)
                        target.append(piece)

        _harvest(before_chunks, "before_swipe")

        start_y = 0.65
        end_y = 0.15
        self.swipe_rel(0.5, start_y, 0.5, end_y, SCROLL_DURATION_SEC)
        time.sleep(SCROLL_PAUSE_SEC)

        _harvest(after_chunks, "after_swipe")

        # Prioritize post-swipe content over initial view
        combined = " | ".join(after_chunks + before_chunks)
        return combined[:INSPECT_TEXT_MAX_LEN]

    def dump_ui(
        self, failed_targets: set[str],
    ) -> tuple[str, list[dict[str, Any]], dict[int, dict[str, Any]]]:
        """Parse UI XML hierarchy into structured element list and coordinate map."""
        try:
            xml_data = self.device.dump_hierarchy(compressed=True)
            root = ET.fromstring(xml_data.encode("utf-8", errors="ignore"))
        except (ET.ParseError, OSError, RuntimeError):
            logger.exception("XML DUMP FATAL")
            return "Unknown", [], {}

        packages = [el.attrib.get("package") for el in root.iter() if el.attrib.get("package")]
        app = Counter(packages).most_common(1)[0][0] if packages else "Unknown"
        elements: list[dict[str, Any]] = []
        el_map: dict[int, dict[str, Any]] = {}
        uid = 0

        for el in root.iter():
            bounds = el.attrib.get("bounds", "")
            if not bounds or bounds == "[0,0][0,0]":
                continue
            coords = re.findall(r"\d+", bounds)
            if len(coords) != 4:
                continue
            x1, y1, x2, y2 = map(int, coords)
            if (x2 - x1) / self.sw < MIN_ELEMENT_REL_SIZE or (y2 - y1) / self.sh < MIN_ELEMENT_REL_SIZE:
                continue

            cx = round(((x1 + x2) / 2) / self.sw, 3)
            cy = round(((y1 + y2) / 2) / self.sh, 3)
            text = el.attrib.get("text", "").strip()
            desc = el.attrib.get("content-desc", "").strip()
            class_name = el.attrib.get("class", "").split(".")[-1]
            is_clickable = (
                el.attrib.get("clickable") == "true"
                or "Button" in class_name
                or el.attrib.get("focusable") == "true"
            )

            if not (text or desc or is_clickable):
                continue

            uid += 1
            norm_el = clean_text_for_match(f"{text} {desc}")
            status = "CLICKABLE" if is_clickable else "TEXT"
            if norm_el and norm_el in failed_targets:
                status = "AVOID_TRAP"

            node: dict[str, Any] = {"id": uid, "cx": cx, "cy": cy, "clickable": is_clickable, "status": status}
            if text:
                node["text"] = text
            if desc:
                node["desc"] = desc
            elements.append(node)
            el_map[uid] = {"x": cx, "y": cy, "clickable": is_clickable}

        return app, elements, el_map


def initialize_system() -> AndroidDevice:
    """Connect to Android device, wake screen, and initialize device wrapper."""
    logger.info("BOOTING ANARCHY CORE...")
    try:
        device = u2.connect() if CONNECTION_TYPE == "usb" else u2.connect(WIFI_TARGET)
        device.shell("input keyevent 224")  # KEYCODE_WAKEUP
        sw, sh = device.window_size()
        device.settings["wait_timeout"] = DEVICE_WAIT_TIMEOUT
        logger.info("CORE ONLINE. Screen: %dx%d", sw, sh)
        return AndroidDevice(device, sw, sh)
    except Exception as e:  # noqa: BLE001 - connection failure is fatal during boot
        logger.critical("ADB FATAL ERROR: %s", e, exc_info=True)
        sys.exit(1)
