"""
Window manager for AutoBTD6.
Locates the BloonsTD6 window, activates it, and retrieves its exact client rect.
"""

import sys
import ctypes
import logging
from typing import Tuple, Optional, Any

logger = logging.getLogger("AutoBTD6.Window")


class WindowManager:
    WINDOW_TITLE = "BloonsTD6"

    def __init__(self, fallback_rect: Optional[Tuple[int, int, int, int]] = None):
        self._is_windows = sys.platform == "win32"
        self._setup_win32_signatures()
        self.fallback_rect = fallback_rect or self.get_screen_dimensions()
        self.hwnd: Optional[int] = None

    def _setup_win32_signatures(self) -> None:
        if not self._is_windows:
            return
        try:
            u32 = ctypes.windll.user32
            u32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
            u32.GetWindowTextLengthW.restype = ctypes.c_int
            u32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            u32.GetWindowTextW.restype = ctypes.c_int
            u32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            u32.GetClassNameW.restype = ctypes.c_int
            u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
            u32.IsWindowVisible.restype = ctypes.c_bool
            u32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            u32.GetClientRect.restype = ctypes.c_bool
            u32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            u32.ClientToScreen.restype = ctypes.c_bool
            u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            u32.SetForegroundWindow.restype = ctypes.c_bool
            u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            u32.ShowWindow.restype = ctypes.c_bool
            u32.IsIconic.argtypes = [ctypes.c_void_p]
            u32.IsIconic.restype = ctypes.c_bool
        except Exception as e:
            logger.debug(f"Win32 API signature setup error: {e}")

    def get_screen_dimensions(self) -> Tuple[int, int, int, int]:
        """Detect actual display dimensions for fallback."""
        if self._is_windows:
            try:
                # Use virtual screen metrics to cover multi-monitor setups
                vx = ctypes.windll.user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
                vy = ctypes.windll.user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
                vw = ctypes.windll.user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
                vh = ctypes.windll.user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
                if vw > 0 and vh > 0:
                    return vx, vy, vw, vh
            except Exception:
                pass
        try:
            import pyautogui
            sz = pyautogui.size()
            return 0, 0, sz[0], sz[1]
        except Exception:
            return 0, 0, 1920, 1080

    def find_window(self) -> Optional[int]:
        """Find the BloonsTD6 window handle."""
        if not self._is_windows:
            return None

        user32 = ctypes.windll.user32

        # 1. Exact match
        hwnd = user32.FindWindowW(None, self.WINDOW_TITLE)
        if hwnd and user32.IsWindowVisible(hwnd):
            self.hwnd = hwnd
            return hwnd

        # 2. Window enumeration (title or class name)
        matched_hwnd = None

        def enum_windows_callback(handle, extra):
            nonlocal matched_hwnd
            if user32.IsWindowVisible(handle):
                # Check title
                length = user32.GetWindowTextLengthW(handle)
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(handle, buffer, length + 1)
                    title = buffer.value.lower()
                    if "bloonstd6" in title or "bloons td 6" in title or "bloons td6" in title:
                        matched_hwnd = handle
                        return False

                # Check window class name (UnityWndClass)
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(handle, cls_buf, 256)
                cls_name = cls_buf.value
                if cls_name == "UnityWndClass":
                    # Check if process is BloonsTD6
                    pid = ctypes.c_ulong()
                    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                    # If handle belongs to active visible Unity window, record as candidate
                    if matched_hwnd is None and length > 0:
                        matched_hwnd = handle

            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows(WNDENUMPROC(enum_windows_callback), 0)

        self.hwnd = matched_hwnd
        return matched_hwnd

    def focus(self) -> bool:
        """Bring the BTD6 window to the foreground."""
        if not self.hwnd and not self.find_window():
            logger.warning("BloonsTD6 window not found to focus.")
            return False

        if not self._is_windows:
            return False

        user32 = ctypes.windll.user32
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE

        user32.SetForegroundWindow(self.hwnd)
        return True

    def get_client_rect(self) -> Tuple[int, int, int, int]:
        """
        Get the screen coordinates of the inner client area (excluding title bar & borders).
        Returns: (left, top, width, height)
        """
        if not self._is_windows or not (self.hwnd or self.find_window()):
            return self.get_screen_dimensions()

        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        rect = RECT()
        if not user32.GetClientRect(self.hwnd, ctypes.byref(rect)):
            return self.get_screen_dimensions()

        width = rect.right - rect.left
        height = rect.bottom - rect.top

        pt = POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(pt))

        if width <= 0 or height <= 0:
            return self.get_screen_dimensions()

        return pt.x, pt.y, width, height

    def capture_client(self) -> Optional[Any]:
        """Capture screenshot of the game client area as BGR numpy array across any monitor."""
        try:
            from PIL import ImageGrab
            import cv2
            import numpy as np

            rect = self.get_client_rect()
            left, top, width, height = rect
            bbox = (left, top, left + width, top + height)
            pil_img = ImageGrab.grab(bbox=bbox, all_screens=True)
            frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            return frame
        except Exception as e:
            logger.error(f"Failed to capture game window: {e}")
            return None
