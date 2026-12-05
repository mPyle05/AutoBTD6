"""
Low-level input controller for AutoBTD6.
Implements hold durations for keypresses and configurable delays to prevent input drops during lag.
"""

import time
import logging
from typing import Tuple, Optional
import pyautogui
import keyboard

logger = logging.getLogger("AutoBTD6.Input")


class InputController:
    def __init__(self, default_hold_time: float = 0.06, default_click_delay: float = 0.15):
        self.default_hold_time = default_hold_time
        self.default_click_delay = default_click_delay
        pyautogui.PAUSE = 0.02
        pyautogui.FAILSAFE = True

    def send_key(self, key: str, hold_time: Optional[float] = None) -> None:
        """Press and hold a key briefly before releasing to ensure game registration."""
        ht = hold_time if hold_time is not None else self.default_hold_time
        try:
            keyboard.press(key)
            time.sleep(ht)
            keyboard.release(key)
        except Exception as e:
            logger.debug(f"Keyboard send_key failed for '{key}': {e}")
            try:
                pyautogui.press(key)
            except Exception:
                pass

    def click(
        self,
        pos: Tuple[int, int],
        delay: Optional[float] = None,
        button: str = "left",
        clicks: int = 1,
    ) -> None:
        """Click at absolute screen position with settling delay."""
        d = delay if delay is not None else self.default_click_delay
        pyautogui.click(pos[0], pos[1], clicks=clicks, button=button)
        if d > 0:
            time.sleep(d)

    def move_to(self, pos: Tuple[int, int], duration: float = 0.0) -> None:
        """Move cursor to position."""
        pyautogui.moveTo(pos[0], pos[1], duration=duration)

    def drag_to(self, pos: Tuple[int, int], duration: float = 0.3) -> None:
        """Drag cursor to position."""
        pyautogui.dragTo(pos[0], pos[1], duration=duration)
