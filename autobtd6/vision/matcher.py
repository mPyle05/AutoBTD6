"""
Multi-resolution template matcher for AutoBTD6.
Supports dynamic template scaling, multi-scale pyramid matching, true ROI searching with
full-screen fallback, and safe screen grabbing.
"""

import os
import time
import logging
from typing import Optional, Tuple, Dict, Union, List
import numpy as np
import cv2

from autobtd6.core.coords import CoordinateMapper
from autobtd6.core.window import WindowManager

logger = logging.getLogger("AutoBTD6.Vision")


class VisionMatcher:
    def __init__(
        self,
        coord_mapper: CoordinateMapper,
        window_mgr: WindowManager,
        img_dir: str = "",
    ):
        self.coord_mapper = coord_mapper
        self.window_mgr = window_mgr
        self.img_dir = img_dir
        self._raw_cache: Dict[str, np.ndarray] = {}
        self._scaled_cache: Dict[Tuple[str, float], np.ndarray] = {}
        self.discovered_scale: Optional[float] = None

    def _resolve_path(self, path: str) -> str:
        # Standardize path separators
        norm = os.path.normpath(path)
        if os.path.isabs(norm) or os.path.exists(norm):
            return norm
        if self.img_dir:
            candidate = os.path.join(self.img_dir, norm)
            if os.path.exists(candidate):
                return candidate
        # Try relative to project root
        if os.path.exists(path):
            return path
        return norm

    def get_raw_template(self, template_path: str) -> Optional[np.ndarray]:
        resolved = self._resolve_path(template_path)
        if not os.path.exists(resolved):
            logger.warning(f"Template image not found: {resolved}")
            return None

        if resolved not in self._raw_cache:
            img = cv2.imread(resolved, cv2.IMREAD_COLOR)
            if img is None:
                logger.error(f"Failed to read image with OpenCV: {resolved}")
                return None
            self._raw_cache[resolved] = img

        return self._raw_cache[resolved]

    def get_template(self, template_path: str, scale: float) -> Optional[np.ndarray]:
        """Loads and scales template image according to target scale factor."""
        raw = self.get_raw_template(template_path)
        if raw is None:
            return None

        scale_key = round(scale, 3)
        if abs(scale_key - 1.0) < 0.02:
            return raw

        resolved = self._resolve_path(template_path)
        cache_key = (resolved, scale_key)
        if cache_key not in self._scaled_cache:
            h, w = raw.shape[:2]
            new_w = max(1, int(round(w * scale_key)))
            new_h = max(1, int(round(h * scale_key)))
            interp = cv2.INTER_AREA if scale_key < 1.0 else cv2.INTER_LINEAR
            scaled = cv2.resize(raw, (new_w, new_h), interpolation=interp)
            self._scaled_cache[cache_key] = scaled

        return self._scaled_cache[cache_key]

    def _safe_screenshot(
        self, roi: Optional[Tuple[int, int, int, int]] = None
    ) -> Tuple[Optional[np.ndarray], int, int]:
        """
        Safely captures the game client area or sub-region across any monitor.
        Returns: (frame_bgr, offset_x, offset_y)
        """
        from PIL import ImageGrab

        if roi is None:
            # Capture live client bbox across any monitor (reads live DWM composited frame)
            cl_left = self.coord_mapper.left
            cl_top = self.coord_mapper.top
            cl_w = self.coord_mapper.width
            cl_h = self.coord_mapper.height
            bbox = (cl_left, cl_top, cl_left + cl_w, cl_top + cl_h)
            try:
                pil_img = ImageGrab.grab(bbox=bbox, all_screens=True)
                frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                if frame is not None and frame.shape[0] > 10 and frame.shape[1] > 10:
                    return frame, cl_left, cl_top
            except Exception as e:
                logger.debug(f"Direct client bbox grab error ({e}), falling back to full virtual desktop crop...")
                try:
                    pil_img = ImageGrab.grab(all_screens=True)
                    full_frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                    import ctypes
                    vx = ctypes.windll.user32.GetSystemMetrics(76) if os.name == "nt" else 0
                    vy = ctypes.windll.user32.GetSystemMetrics(77) if os.name == "nt" else 0
                    rel_x = cl_left - vx
                    rel_y = cl_top - vy
                    crop = full_frame[rel_y : rel_y + cl_h, rel_x : rel_x + cl_w]
                    return crop, cl_left, cl_top
                except Exception as e2:
                    logger.error(f"Failed to capture game client area: {e2}")
                    return None, 0, 0
            except Exception as e:
                logger.debug(f"Direct client bbox grab error ({e}), falling back to full virtual desktop crop...")
                try:
                    pil_img = ImageGrab.grab(all_screens=True)
                    full_frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                    import ctypes
                    vx = ctypes.windll.user32.GetSystemMetrics(76) if os.name == "nt" else 0
                    vy = ctypes.windll.user32.GetSystemMetrics(77) if os.name == "nt" else 0
                    rel_x = cl_left - vx
                    rel_y = cl_top - vy
                    crop = full_frame[rel_y : rel_y + cl_h, rel_x : rel_x + cl_w]
                    return crop, cl_left, cl_top
                except Exception as e2:
                    logger.error(f"Failed to capture game client area: {e2}")
                    return None, 0, 0

        # Sub-region capture (ROI)
        rx, ry, rw, rh = roi
        bbox = (rx, ry, rx + rw, ry + rh)
        try:
            pil_img = ImageGrab.grab(bbox=bbox, all_screens=True)
            frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            return frame, rx, ry
        except Exception:
            try:
                pil_img = ImageGrab.grab(all_screens=True)
                full_frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                import ctypes
                vx = ctypes.windll.user32.GetSystemMetrics(76) if os.name == "nt" else 0
                vy = ctypes.windll.user32.GetSystemMetrics(77) if os.name == "nt" else 0
                rel_x = rx - vx
                rel_y = ry - vy
                crop = full_frame[rel_y : rel_y + rh, rel_x : rel_x + rw]
                return crop, rx, ry
            except Exception as e:
                logger.error(f"ROI capture failed: {e}")
                return None, 0, 0

    def _get_candidate_scales(self) -> List[float]:
        """Generates fast ordered candidate scales to test."""
        scales = []
        # 1. Discovered scale if verified
        if self.discovered_scale is not None:
            scales.append(self.discovered_scale)

        # 2. Calculated scale from window dimensions (e.g. 0.571 for 1142p from 2000p)
        expected = round(self.coord_mapper.template_scale, 3)
        if expected not in scales and expected >= 0.40:
            scales.append(expected)

        # 3. Native 1.0
        if 1.0 not in scales:
            scales.append(1.0)

        # 4. Standard common fallbacks
        for s in (0.54, 0.72, 0.50, 0.60):
            if s not in scales:
                scales.append(s)

        return scales

    def _match_in_frame(
        self,
        frame: np.ndarray,
        template_path: str,
        threshold: float,
        offset_x: int,
        offset_y: int,
    ) -> Optional[Tuple[int, int]]:
        """Matches template against given frame with DPI-scaled screen coordinates."""
        fh, fw = frame.shape[:2]
        candidate_scales = self._get_candidate_scales()

        # Scale factor between frame buffer pixels and desktop screen pixels (handles Windows DPI scaling)
        scale_x = self.coord_mapper.width / fw if fw else 1.0
        scale_y = self.coord_mapper.height / fh if fh else 1.0

        best_val = -1.0
        best_loc = None
        best_scale = None

        for s in candidate_scales:
            template = self.get_template(template_path, scale=s)
            if template is None:
                continue

            th, tw = template.shape[:2]
            if fh < th or fw < tw:
                continue

            res = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)

            center_frame_x = max_loc[0] + tw / 2
            center_frame_y = max_loc[1] + th / 2

            click_screen_x = int(round(offset_x + (center_frame_x * scale_x)))
            click_screen_y = int(round(offset_y + (center_frame_y * scale_y)))

            if max_val > best_val:
                best_val = max_val
                best_scale = s
                best_loc = (click_screen_x, click_screen_y)

            if max_val >= threshold:
                # Confirmed match! Lock scale if high confidence
                if max_val >= 0.80 and self.discovered_scale != s:
                    self.discovered_scale = s
                    logger.debug(f"Locked in template scale: {s:.3f}")
                logger.debug(
                    f"Match '{template_path}' at scale {s:.2f} (confidence: {max_val:.3f}) -> {best_loc}"
                )
                return best_loc

        return None

    def find_with_score(
        self,
        template_path: str,
        threshold: float = 0.70,
        roi: Optional[Tuple[Union[int, float], ...]] = None,
        is_norm_roi: bool = False,
    ) -> Tuple[Optional[Tuple[int, int]], float, Optional[float]]:
        """
        Locates template and returns: (location, best_confidence_score, best_scale).
        Useful for diagnostics and fine-tuning.
        """
        frame, ox, oy = self._safe_screenshot(roi=roi)
        if frame is None:
            return None, 0.0, None

        fh, fw = frame.shape[:2]
        candidate_scales = self._get_candidate_scales()

        scale_x = self.coord_mapper.width / fw if fw else 1.0
        scale_y = self.coord_mapper.height / fh if fh else 1.0

        best_val = -1.0
        best_loc = None
        best_scale = None

        for s in candidate_scales:
            template = self.get_template(template_path, scale=s)
            if template is None:
                continue

            th, tw = template.shape[:2]
            if fh < th or fw < tw:
                continue

            res = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)

            center_frame_x = max_loc[0] + tw / 2
            center_frame_y = max_loc[1] + th / 2

            click_screen_x = int(round(ox + (center_frame_x * scale_x)))
            click_screen_y = int(round(oy + (center_frame_y * scale_y)))

            if max_val > best_val:
                best_val = max_val
                best_scale = s
                best_loc = (click_screen_x, click_screen_y)

        if best_val >= threshold:
            if self.discovered_scale != best_scale:
                self.discovered_scale = best_scale
            return best_loc, best_val, best_scale

        return None, best_val, best_scale

    def find(
        self,
        template_path: str,
        threshold: float = 0.70,
        roi: Optional[Tuple[Union[int, float], ...]] = None,
        is_norm_roi: bool = False,
    ) -> Optional[Tuple[int, int]]:
        """
        Locate template on screen.
        If roi is given, attempts ROI first; if ROI misses, falls back to full screen.
        :param template_path: Path to template image
        :param threshold: Confidence threshold (default 0.70)
        :param roi: (x, y, w, h) bounding box to restrict search
        :param is_norm_roi: If True, roi is treated as (nx, ny, nw, nh)
        :return: (screen_x, screen_y) of center of match, or None
        """
        # 1. If ROI is specified, restrict search strictly to that region
        if roi:
            if is_norm_roi:
                rx, ry, rw, rh = self.coord_mapper.norm_rect_to_screen(*roi)
            else:
                rx, ry, rw, rh = [int(v) for v in roi]

            crop, ox, oy = self._safe_screenshot(roi=(rx, ry, rw, rh))
            if crop is None:
                return None
            return self._match_in_frame(crop, template_path, threshold, ox, oy)

        # 2. Game client window search
        frame, ox, oy = self._safe_screenshot(roi=None)
        if frame is None:
            return None

        return self._match_in_frame(frame, template_path, threshold, ox, oy)

    def click(
        self,
        template_path: str,
        timeout: float = 5.0,
        delay: float = 0.2,
        confidence: float = 0.70,
        roi: Optional[Tuple[Union[int, float], ...]] = None,
        is_norm_roi: bool = False,
    ) -> bool:
        """Wait for template to appear and click it."""
        import pyautogui

        deadline = time.time() + timeout
        while time.time() < deadline:
            loc = self.find(template_path, threshold=confidence, roi=roi, is_norm_roi=is_norm_roi)
            if loc:
                pyautogui.click(loc)
                time.sleep(delay)
                return True
            time.sleep(0.1)
        return False
