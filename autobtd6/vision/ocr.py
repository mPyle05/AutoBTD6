"""
Round number detection using Tesseract OCR with adaptive image preprocessing.
Supports multiple screen ratios and top-right search fallbacks.
"""

import os
import shutil
import logging
from typing import Optional, Tuple
import numpy as np
import cv2

from autobtd6.core.coords import CoordinateMapper
from autobtd6.config import Config

logger = logging.getLogger("AutoBTD6.OCR")


class RoundReader:
    def __init__(self, coord_mapper: CoordinateMapper, config: Config):
        self.coord_mapper = coord_mapper
        self.config = config
        self._init_tesseract()

    def _init_tesseract(self) -> None:
        try:
            import pytesseract

            if os.path.exists(self.config.tesseract_cmd):
                pytesseract.pytesseract.tesseract_cmd = self.config.tesseract_cmd
            elif shutil.which("tesseract"):
                pytesseract.pytesseract.tesseract_cmd = shutil.which("tesseract")
            else:
                logger.warning(
                    f"Tesseract OCR executable not found at '{self.config.tesseract_cmd}' or in PATH."
                )
        except ImportError:
            logger.error("pytesseract package is not installed.")

    def _preprocess_and_ocr(self, img_bgr: np.ndarray) -> str:
        try:
            import pytesseract

            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
            eq = cv2.equalizeHist(gray)
            _, thr = cv2.threshold(eq, 200, 255, cv2.THRESH_BINARY)
            final = cv2.bitwise_not(thr)

            tess_config = r"--psm 7 -c tessedit_char_whitelist=0123456789/"
            text = pytesseract.image_to_string(final, config=tess_config)
            return text.strip()
        except Exception as e:
            logger.debug(f"Tesseract invocation error: {e}")
            return ""

    def read_round_raw(self) -> str:
        """Capture the round region, preprocess, and run OCR across any monitor."""
        try:
            from PIL import ImageGrab

            # 1. Primary ROI from normalized config within the game client area
            roi = self.coord_mapper.norm_rect_to_screen(*self.config.round_region_norm)
            rx, ry, rw, rh = roi
            bbox = (rx, ry, rx + rw, ry + rh)

            pil_img = ImageGrab.grab(bbox=bbox, all_screens=True)
            frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            text = self._preprocess_and_ocr(frame)
            if "/" in text or text.isdigit():
                return text

            # 2. Broader top-right search within the game client area
            cl_left = self.coord_mapper.left
            cl_top = self.coord_mapper.top
            cl_w = self.coord_mapper.width
            cl_h = self.coord_mapper.height

            bx = int(cl_left + cl_w * 0.55)
            by = cl_top
            bw = int(cl_w * 0.45)
            bh = int(cl_h * 0.25)
            bbox_broad = (bx, by, bx + bw, by + bh)

            pil_broad = ImageGrab.grab(bbox=bbox_broad, all_screens=True)
            frame_broad = cv2.cvtColor(np.array(pil_broad), cv2.COLOR_RGB2BGR)
            return self._preprocess_and_ocr(frame_broad)

        except Exception as e:
            logger.debug(f"OCR error: {e}")
            return ""

    def get_current_round(self) -> Optional[int]:
        """Extract the current round as an integer."""
        raw = self.read_round_raw()
        if not raw:
            return None

        cleaned = raw.replace(" ", "")

        if "/" in cleaned:
            parts = cleaned.split("/")
            try:
                num = int(parts[0])
                if 1 <= num <= 500:
                    return num
            except ValueError:
                pass

        digits = "".join(ch for ch in cleaned if ch.isdigit())
        if digits:
            try:
                num = int(digits)
                if 1 <= num <= 500:
                    return num
            except ValueError:
                pass

        return None
