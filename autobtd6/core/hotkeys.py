"""
Global hotkey listener for emergency stop and pause/resume.
"""

import logging
from typing import Callable, Optional

logger = logging.getLogger("AutoBTD6.Hotkeys")


class HotkeyListener:
    def __init__(
        self,
        on_pause_toggle: Optional[Callable[[], None]] = None,
        on_stop: Optional[Callable[[], None]] = None,
    ):
        self.on_pause_toggle = on_pause_toggle
        self.on_stop = on_stop
        self._registered = False

    def start(self) -> None:
        try:
            import keyboard

            if self.on_pause_toggle:
                keyboard.add_hotkey("F9", self.on_pause_toggle)
                logger.info("Bound F9: Pause / Resume")

            if self.on_stop:
                keyboard.add_hotkey("F12", self.on_stop)
                logger.info("Bound F12: Emergency Stop")

            self._registered = True
        except Exception as e:
            logger.warning(f"Could not register global hotkeys: {e}")

    def stop(self) -> None:
        if self._registered:
            try:
                import keyboard

                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
            self._registered = False
