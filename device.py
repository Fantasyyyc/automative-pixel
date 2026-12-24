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
        self._scroll_bounds: tuple[float, float] = (SCROLL_TOP_REL, SCROLL_BOTTOM_REL)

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

    def _compute_scroll_bounds(self, root: ET.Element) -> tuple[float, float]:
        """Compute safe vertical swipe (y_top, y_bottom) from scrollable XML nodes."""
        sticky_top_y2 = 0.0
        vertical_candidates: list[tuple[int, float, float, float]] = []

        for el in root.iter():
            if el.attrib.get("scrollable") != "true":
                continue
            bounds = el.attrib.get("bounds", "")
            coords = re.findall(r"\d+", bounds)
            if len(coords) != 4:
                continue
            x1, y1, x2, y2 = map(int, coords)
            w_rel = (x2 - x1) / self.sw
            h_rel = (y2 - y1) / self.sh
            y1_rel = y1 / self.sh
            y2_rel = y2 / self.sh

            # Wide horizontal strip near top (filter/chip bars that sit over feeds)
            if w_rel >= 0.70 and h_rel <= 0.14 and y2_rel <= 0.38:
                sticky_top_y2 = max(sticky_top_y2, y2_rel)
                continue

            if w_rel >= 0.80 and h_rel >= 0.30:
                cls = el.attrib.get("class", "").split(".")[-1]
                # Prefer actual list/feed views over outer wrapper ScrollViews
                priority = 1 if cls in ("RecyclerView", "ListView", "NestedScrollView") else 0
                vertical_candidates.append((priority, h_rel, y1_rel, y2_rel))

        if not vertical_candidates:
            return SCROLL_TOP_REL, SCROLL_BOTTOM_REL

        _, _, c_y1, c_y2 = max(vertical_candidates, key=lambda item: (item[0], item[1]))
        y_top = round(max(c_y1 + 0.08, sticky_top_y2 + 0.05, 0.28), 3)
        y_bottom = round(min(c_y2 - 0.12, 0.82), 3)

        # Fallback if detected scrollable window is too narrow for a reliable swipe
        if (y_bottom - y_top) < 0.25:
            return SCROLL_TOP_REL, SCROLL_BOTTOM_REL
        return y_top, y_bottom

    def scroll(self, direction: str, multiplier: int) -> None:
        """Scroll vertically in the specified direction using dynamic safe bounds."""
        y_top, y_bottom = self._scroll_bounds
        multiplier = max(1, multiplier)
        for i in range(multiplier):
            if direction == "scroll_down":
                self.swipe_rel(0.5, y_bottom, 0.5, y_top, SCROLL_DURATION_SEC)
            else:
                self.swipe_rel(0.5, y_top, 0.5, y_bottom, SCROLL_DURATION_SEC)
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
                                "-t", "Automative Pixel", "Report", text])
        except Exception:  # noqa: BLE001
            logger.exception("Notification failed")

    def screenshot_with_marks(self, elements: list[dict[str, Any]]) -> str:
        """Capture screenshot with Set-of-Marks element IDs, returning base64 JPEG."""
        _, b64_marked = self.screenshot_pair(elements)
        return b64_marked

    @staticmethod
    def _draw_som_marks(img: Image.Image, elements: list[dict[str, Any]]) -> Image.Image:
        """Render bold outlined bounds and legible corner ID badges without hiding labels."""
        try:
            font = ImageFont.truetype("arialbd.ttf", MARK_FONT_SIZE)
        except OSError:
            try:
                font = ImageFont.truetype("arial.ttf", MARK_FONT_SIZE)
            except OSError:
                font = ImageFont.load_default()

        base = img.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        rw, rh = base.size

        # Single high-contrast color so overlapping/adjacent outlines stay calm and legible
        outline_rgba = (255, 214, 0, 215)
        badge_fill = (255, 214, 0, 240)
        badge_border = (0, 0, 0, 240)
        text_fill = (0, 0, 0, 255)
        placed_badges: list[tuple[int, int, int, int]] = []

        def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
            return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])

        # Skip drawing empty wrapper boxes when another clickable node has almost identical bounds
        clickable_els = [el for el in elements if el.get("clickable")]
        labeled_bounds = [
            el["bounds"]
            for el in clickable_els
            if el.get("bounds") and (el.get("text") or el.get("desc"))
        ]

        def _is_redundant_wrapper(el: dict[str, Any]) -> bool:
            b = el.get("bounds")
            if not b or el.get("text") or el.get("desc"):
                return False
            return any(
                abs(b[0] - lb[0]) < 0.01
                and abs(b[1] - lb[1]) < 0.01
                and abs(b[2] - lb[2]) < 0.01
                and abs(b[3] - lb[3]) < 0.01
                for lb in labeled_bounds
            )

        for el in clickable_els:
            if _is_redundant_wrapper(el):
                continue

            bounds = el.get("bounds")
            if bounds and len(bounds) == 4:
                bx1 = int(bounds[0] * rw)
                by1 = int(bounds[1] * rh)
                bx2 = int(bounds[2] * rw)
                by2 = int(bounds[3] * rh)
                # Skip drawing outer edge on full-screen wrappers to reduce box clutter
                if not ((bounds[2] - bounds[0]) > 0.92 and (bounds[3] - bounds[1]) > 0.70):
                    draw.rectangle([bx1, by1, bx2, by2], outline=outline_rgba, width=2)
                lx, ly = bx1, by1
            else:
                lx = int(el["cx"] * rw)
                ly = int(el["cy"] * rh)

            label = str(el["id"])
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            bw, bh = tw + 6, th + 4

            # Place badge above top-left edge so leading digits (e.g. prices) stay visible
            if bounds and len(bounds) == 4 and ly >= bh:
                ly = ly - bh

            lx = max(0, min(lx, rw - bw))
            ly = max(0, min(ly, rh - bh))
            rect = (lx, ly, lx + bw, ly + bh)

            # Nudge badge so colliding labels never overlap each other
            for _ in range(10):
                hit = next((p for p in placed_badges if _overlaps(rect, p)), None)
                if hit is None:
                    break
                if hit[2] + 2 + bw <= rw:
                    lx = hit[2] + 2
                else:
                    lx = max(0, min(bx1 if bounds else lx, rw - bw))
                    ly = min(rh - bh, hit[3] + 2)
                rect = (lx, ly, lx + bw, ly + bh)

            placed_badges.append(rect)
            draw.rectangle(rect, fill=badge_fill, outline=badge_border, width=1)
            draw.text((lx + 3 - bbox[0], ly + 2 - bbox[1]), label, fill=text_fill, font=font)

        return Image.alpha_composite(base, overlay).convert("RGB")

    def screenshot_pair(self, elements: list[dict[str, Any]]) -> tuple[str, str]:
        """Capture one screenshot and return (b64_raw, b64_marked) base64 JPEGs."""
        img = self.device.screenshot()
        w, h = img.size
        scale = SCREENSHOT_MAX_SIDE / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

        raw_buf = io.BytesIO()
        img.save(raw_buf, format="JPEG", quality=SCREENSHOT_JPEG_QUALITY)
        b64_raw = base64.b64encode(raw_buf.getvalue()).decode("utf-8")

        marked_img = self._draw_som_marks(img, elements)
        marked_buf = io.BytesIO()
        marked_img.save(marked_buf, format="JPEG", quality=SCREENSHOT_JPEG_QUALITY)
        b64_marked = base64.b64encode(marked_buf.getvalue()).decode("utf-8")
        return b64_raw, b64_marked

    def dump_screen_texts(self) -> set[str]:
        """Return set of visible text/content-desc strings on the current screen."""
        try:
            xml_data = self.device.dump_hierarchy(compressed=True)
            root = ET.fromstring(xml_data.encode("utf-8", errors="ignore"))
        except (ET.ParseError, OSError, RuntimeError):
            logger.exception("dump_screen_texts failed")
            return set()

        texts: set[str] = set()
        for el in root.iter():
            for attr in ("text", "content-desc"):
                val = el.attrib.get(attr, "").strip()
                if len(val) >= 2:
                    texts.add(val)
        return texts

    def inspect_card_text(
        self,
        debug_prefix: str | None = None,
        base_texts: set[str] | None = None,
    ) -> tuple[str, bool]:
        """Extract full card text before and after scrolling.

        Returns (harvested_text, screen_changed). When ``base_texts`` is provided and
        most of those texts are still on screen after clicking, skips swiping and
        returns ``("", False)`` so the caller does not press back out of the list.
        """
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

        if base_texts:
            before_set = set(before_chunks)
            overlap = len(base_texts & before_set) / len(base_texts)
            if overlap >= 0.70:
                logger.warning(
                    "inspect_card_text: screen did not change (overlap=%.2f) — skipping swipe & back",
                    overlap,
                )
                return "", False

        start_y = 0.65
        end_y = 0.15
        self.swipe_rel(0.5, start_y, 0.5, end_y, SCROLL_DURATION_SEC)
        time.sleep(SCROLL_PAUSE_SEC)

        _harvest(after_chunks, "after_swipe")

        # Prioritize post-swipe content over initial view
        combined = " | ".join(after_chunks + before_chunks)
        return combined[:INSPECT_TEXT_MAX_LEN], True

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

        self._scroll_bounds = self._compute_scroll_bounds(root)
        all_packages = [el.attrib.get("package") for el in root.iter() if el.attrib.get("package")]
        app_packages = [p for p in all_packages if p not in ("com.android.systemui", "android")]
        packages = app_packages if app_packages else all_packages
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
                or ("EditText" in class_name and el.attrib.get("focusable") == "true")
            )

            if not (text or desc or is_clickable):
                continue

            uid += 1
            norm_el = clean_text_for_match(f"{text} {desc}")
            status = "CLICKABLE" if is_clickable else "TEXT"
            if norm_el and norm_el in failed_targets:
                status = "AVOID_TRAP"

            node: dict[str, Any] = {
                "id": uid,
                "cx": cx,
                "cy": cy,
                "bounds": (
                    round(x1 / self.sw, 4),
                    round(y1 / self.sh, 4),
                    round(x2 / self.sw, 4),
                    round(y2 / self.sh, 4),
                ),
                "clickable": is_clickable,
                "status": status,
            }
            if text:
                node["text"] = text
            if desc:
                node["desc"] = desc
            elements.append(node)
            el_map[uid] = {"x": cx, "y": cy, "clickable": is_clickable}

        return app, elements, el_map


def initialize_system() -> AndroidDevice:
    """Connect to Android device via USB or Wi-Fi ADB based on CONNECTION_TYPE."""
    import subprocess

    logger.info("Initializing Automative Pixel...")

    if CONNECTION_TYPE.strip().lower() == "usb":
        logger.info("Connecting to Android device over USB...")
        try:
            out = subprocess.check_output(["adb", "devices"], text=True, timeout=15)
            usb_serials = [
                line.split()[0]
                for line in out.splitlines()[1:]
                if "\tdevice" in line and ":" not in line.split()[0]
            ]
            serial = usb_serials[0] if usb_serials else None
            device = u2.connect(serial) if serial else u2.connect()
            device.window_size()
            logger.info("Connected via USB successfully (%s).", serial or "default")
        except Exception as e:  # noqa: BLE001
            logger.critical("ADB USB FATAL ERROR: Cannot connect over USB. Error: %s", e)
            sys.exit(1)
    else:
        target = WIFI_TARGET if ":" in WIFI_TARGET else f"{WIFI_TARGET}:5555"
        logger.info("Connecting to Android device at %s ...", target)

        # adb connect uses /root/.android/adbkey (mounted from Windows) — phone already trusts this key
        subprocess.run(["adb", "connect", target], capture_output=True, timeout=5)

        try:
            device = u2.connect(target)
            device.window_size()
            logger.info("Connected to %s successfully.", target)
        except Exception as e:  # noqa: BLE001
            logger.critical(
                "ADB FATAL ERROR: Cannot connect to %s. "
                "Run start.bat to rediscover device. Error: %s",
                target, e,
            )
            sys.exit(1)

    try:
        device.shell("input keyevent 224")  # KEYCODE_WAKEUP
        sw, sh = device.window_size()
        device.settings["wait_timeout"] = DEVICE_WAIT_TIMEOUT
        logger.info("CORE ONLINE. Screen: %dx%d", sw, sh)
        return AndroidDevice(device, sw, sh)
    except Exception as e:  # noqa: BLE001
        logger.critical("ADB initialization failed after connection: %s", e, exc_info=True)
        sys.exit(1)


