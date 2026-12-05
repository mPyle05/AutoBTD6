"""
Vision and OCR diagnostic tool for AutoBTD6.
Tests live template matching confidence, dynamic scaling, and OCR round reading across multiple monitors.
Saves a live debug capture to debug_capture.png for visual verification.
"""

import os
import cv2
import numpy as np
import logging
from autobtd6.config import Config
from autobtd6.core.coords import CoordinateMapper
from autobtd6.core.window import WindowManager
from autobtd6.vision.matcher import VisionMatcher
from autobtd6.vision.ocr import RoundReader

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s]: %(message)s")
logger = logging.getLogger("TestVision")


def run_vision_test() -> None:
    print("\n=======================================================")
    print("           AutoBTD6 Live Vision Diagnostic             ")
    print("=======================================================")

    config = Config()
    window_mgr = WindowManager()
    hwnd = window_mgr.find_window()

    client_rect = window_mgr.get_client_rect()
    print(f"Game Window Found: {'YES (hwnd ' + str(hwnd) + ')' if hwnd else 'NO (using active screen fallback)'}")
    print(f"Desktop Window Area: left={client_rect[0]}, top={client_rect[1]}, width={client_rect[2]}, height={client_rect[3]}")

    coord_mapper = CoordinateMapper(client_rect=client_rect, base_resolution=config.base_resolution)
    vision = VisionMatcher(coord_mapper, window_mgr)
    ocr = RoundReader(coord_mapper, config)

    # 1. Grab test frame directly
    test_frame, ox, oy = vision._safe_screenshot(roi=None)
    if test_frame is not None:
        fh, fw = test_frame.shape[:2]
        mean_val = float(test_frame.mean())
        cv2.imwrite("debug_capture.png", test_frame)
        scale_dpi_x = client_rect[2] / fw if fw else 1.0
        print(f"[Capture OK] Buffer: {fw}x{fh} | Mean Brightness: {mean_val:.1f} | DPI Scaling: {1.0/scale_dpi_x:.2f}x")
    else:
        print("[ALERT] Failed to capture game frame!")

    # 2. Test all UI templates
    test_templates = [
        ("Home / Play Button", "img/play.png"),
        ("In-Game Upgrades Menu", "img/upgrades.png"),
        ("Map Select Expert Tab", "img/expert.png"),
        ("Collection Event Claim", "img/collect.png"),
        ("In-Game Tower Cancel", "img/close.png"),
        ("In-Game Tower Sell", "img/sell.png"),
        ("Victory Screen Banner", "img/victory.png"),
        ("Defeat Screen Banner", "img/defeat.png"),
        ("Hard Difficulty Icon", "modes/hard.png"),
        ("Impoppable Mode Icon", "modes/impoppable.png"),
    ]

    print("\n--- Scanning Game Elements (Target Threshold: >= 0.75) ---")
    matched_any = False
    for label, path in test_templates:
        loc, score, scale = vision.find_with_score(path, threshold=0.75)
        scale_str = f"{scale:.3f}" if scale is not None else "N/A"
        if loc:
            matched_any = True
            print(f"  [FOUND] {label:24} -> Confidence: {score*100:.1f}% (scale {scale_str}) @ Screen ({loc[0]}, {loc[1]})")
        else:
            print(f"  [MISS]  {label:24} -> Confidence: {score*100:.1f}%")

    if vision.discovered_scale:
        print(f"\nLocked In Optimal Scale: {vision.discovered_scale:.3f}")

    print("\n--- Testing Round OCR ---")
    raw_ocr = ocr.read_round_raw()
    round_val = ocr.get_current_round()
    print(f"Raw OCR Output:       '{raw_ocr}'")
    print(f"Parsed Current Round: {round_val}")

    print("\n=======================================================")
    if matched_any:
        print("RESULT: Vision is working with high precision!")
    else:
        print("RESULT: No game elements detected. Check 'debug_capture.png'.")
    print("=======================================================\n")


if __name__ == "__main__":
    run_vision_test()
