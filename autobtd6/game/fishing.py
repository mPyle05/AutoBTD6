"""
Automated Fishing Minigame Solver, Speed-Optimized Capture, & Pattern Learner
for Bloons TD 6 (Legends DLC).

Key capabilities:
- High-speed persistent Win32 BitBlt capture (zero per-frame heap/Pillow overhead)
  with seamless multi-monitor & high-DPI fallback.
- Vectorized NumPy meter & fish centroid tracking with occlusion bridging.
- Automatic trajectory logging (`fish_patterns/`) and loop/prefix pattern learning.
- Real-time OnlinePatternPredictor feeding 0.20s horizon anticipation into a
  relative-velocity sliding-mode controller for fast turns and dashes.
- Safe F9 Pause/Resume and F12 Emergency Stop hotkeys that always release mouse hold.
"""

from __future__ import annotations

import os
import re
import sys
import json
import time
import shutil
import ctypes
import logging
from dataclasses import dataclass, asdict
from enum import Enum, auto
from typing import Optional, Tuple, Any, List, Sequence, Dict

from autobtd6.config import Config
from autobtd6.core.coords import CoordinateMapper
from autobtd6.core.window import WindowManager
from autobtd6.core.hotkeys import HotkeyListener
from autobtd6.game.fish_patterns import (
    DEFAULT_PATTERNS_DIR,
    FishPattern,
    OnlinePatternPredictor,
    PatternLibrary,
)

logger = logging.getLogger("AutoBTD6.Fishing")


class FishingState(Enum):
    SCANNING = auto()
    CAST_READY = auto()
    WAIT_BITE = auto()
    REELING = auto()
    POST_CATCH = auto()


@dataclass
class FishingProfile:
    """Color thresholds, control gains, and optional calibrated normalized ROIs."""

    # UI RGB colors (verified empirically on BTD6 Legends fishing minigame)
    fish_rgb: Tuple[int, int, int] = (0, 174, 255)
    fish_tol: int = 40
    bar_min_rgb: int = 212
    cast_rgb: Tuple[int, int, int] = (255, 162, 0)
    cast_tol: int = 34
    reel_rgb: Tuple[int, int, int] = (173, 191, 195)
    reel_tol: int = 28
    continue_green_rgb: Tuple[int, int, int] = (86, 206, 0)
    continue_green_tol: int = 44

    # Dual-regime controller: calm comfort-band hovering + crisp reactive/predicted dash tracking
    horizon_sec: float = 0.14
    fast_vel_threshold: float = 0.55
    fast_band: float = 0.022
    fast_dwell_sec: float = 0.048
    hover_band_frac: float = 0.32
    hover_dwell_sec: float = 0.110
    urgent_edge_frac: float = 0.42
    reactive_lead_sec: float = 0.040
    max_fish_vel: float = 6.5

    # Loop & timing parameters
    target_loop_dt: float = 0.006  # ~160 Hz ceiling
    wait_bite_poll_dt: float = 0.008  # Fast bite -> catch reaction (<10ms)
    miss_release_sec: float = 0.09
    miss_exit_sec: float = 0.55
    bite_timeout_sec: float = 20.0
    cast_cooldown_sec: float = 0.30

    # Pattern learning & OCR config
    patterns_dir: str = DEFAULT_PATTERNS_DIR
    tesseract_cmd: str = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

    # Normalized ROIs: (nx, ny, nw, nh) relative to BTD6 client rect
    meter_roi_norm: Optional[Tuple[float, float, float, float]] = None
    button_roi_norm: Optional[Tuple[float, float, float, float]] = None
    button_pos_norm: Optional[Tuple[float, float]] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, path: str) -> "FishingProfile":
        profile = cls()
        if not os.path.exists(path):
            return profile
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key in ("meter_roi_norm", "button_roi_norm"):
                if isinstance(data.get(key), list) and len(data[key]) == 4:
                    setattr(profile, key, tuple(float(v) for v in data[key]))
            if isinstance(data.get("button_pos_norm"), list) and len(data["button_pos_norm"]) == 2:
                profile.button_pos_norm = (
                    float(data["button_pos_norm"][0]),
                    float(data["button_pos_norm"][1]),
                )
        except Exception as e:
            logger.warning(f"Failed to load fishing calibration '{path}': {e}")
        return profile

    def save_json(self, path: str) -> None:
        payload = {
            "meter_roi_norm": list(self.meter_roi_norm) if self.meter_roi_norm else None,
            "button_roi_norm": list(self.button_roi_norm) if self.button_roi_norm else None,
            "button_pos_norm": list(self.button_pos_norm) if self.button_pos_norm else None,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)


@dataclass
class MeterReading:
    """Measured pixel positions inside the cropped vertical meter frame."""

    fish_y: Optional[float] = None
    bar_top: Optional[float] = None
    bar_bottom: Optional[float] = None
    bar_center: Optional[float] = None
    bar_height: Optional[float] = None
    frame_height: int = 0
    frame_width: int = 0


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def aspect_meter_fallback_norm(client_w: int, client_h: int) -> Tuple[float, float, float, float]:
    """
    Compute an aspect-aware fallback meter ROI (nx, ny, nw, nh) inside any BTD6 client rect.
    Anchored relative to horizontal center + height scale so 16:9, 16:10, and 21:9 stay aligned.
    """
    if client_w <= 0 or client_h <= 0:
        return (0.50, 0.10, 0.10, 0.66)

    cx_px = (client_w * 0.5) + (0.1267 * client_h)
    roi_w_px = max(60.0, 0.11 * client_h)
    top_px = 0.09 * client_h
    roi_h_px = 0.66 * client_h

    nx = _clamp((cx_px - roi_w_px * 0.5) / client_w, 0.0, 1.0 - (roi_w_px / client_w))
    ny = _clamp(top_px / client_h, 0.0, 0.90)
    nw = _clamp(roi_w_px / client_w, 0.03, 0.30)
    nh = _clamp(roi_h_px / client_h, 0.30, 0.85)
    return (round(nx, 4), round(ny, 4), round(nw, 4), round(nh, 4))


def aspect_button_fallback_norm(client_w: int, client_h: int) -> Tuple[float, float]:
    """Compute fallback Cast/Reel button center (nx, ny) inside any BTD6 client rect."""
    if client_w <= 0 or client_h <= 0:
        return (0.5535, 0.8236)

    bx_px = (client_w * 0.5) + (0.1278 * client_h)
    by_px = 0.8236 * client_h
    return (round(_clamp(bx_px / client_w, 0.05, 0.95), 4), round(_clamp(by_px / client_h, 0.05, 0.95), 4))


def meter_roi_from_button_norm(
    button_cx_norm: float, client_w: int, client_h: int
) -> Tuple[float, float, float, float]:
    """Infer vertical meter lane aligned above a detected Cast button."""
    if client_w <= 0 or client_h <= 0:
        return aspect_meter_fallback_norm(client_w, client_h)
    roi_nw = _clamp(max(70.0 / client_w, 0.13 * (client_h / client_w)), 0.05, 0.25)
    nx = _clamp(button_cx_norm - (roi_nw * 0.5), 0.0, 1.0 - roi_nw)
    return (round(nx, 4), 0.08, round(roi_nw, 4), 0.68)


def find_contiguous_1d_clusters(
    row_weights: Sequence[int],
    min_row_weight: int = 1,
    max_gap: int = 2,
) -> List[Tuple[int, int, int]]:
    """
    Group active 1D row weights into contiguous (start_y, end_y, total_weight) clusters.
    Pure-Python helper used directly by unit tests and non-NumPy callers.
    """
    clusters: List[Tuple[int, int, int]] = []
    cur_start: Optional[int] = None
    cur_end: int = -1
    cur_weight: int = 0
    gap: int = 0

    for y, w in enumerate(row_weights):
        if w >= min_row_weight:
            if cur_start is None:
                cur_start = y
                cur_end = y
                cur_weight = int(w)
                gap = 0
            elif gap <= max_gap:
                cur_end = y
                cur_weight += int(w)
                gap = 0
            else:
                clusters.append((cur_start, cur_end, cur_weight))
                cur_start = y
                cur_end = y
                cur_weight = int(w)
                gap = 0
        else:
            if cur_start is not None:
                gap += 1
                if gap > max_gap:
                    clusters.append((cur_start, cur_end, cur_weight))
                    cur_start = None
                    cur_end = -1
                    cur_weight = 0
                    gap = 0

    if cur_start is not None:
        clusters.append((cur_start, cur_end, cur_weight))

    return clusters


def extract_meter_reading_from_row_counts(
    fish_row_counts: Sequence[int],
    white_row_counts: Sequence[int],
    frame_width: int,
    typical_bar_h: Optional[float] = None,
) -> MeterReading:
    """
    Extract robust fish centroid and white catch bar bounds from per-row pixel counts.
    Bridges interior white-bar occlusions caused when the fish icon overlaps the bar.
    """
    fh = len(white_row_counts)
    reading = MeterReading(frame_height=fh, frame_width=frame_width)
    if fh == 0 or frame_width <= 0:
        return reading

    # 1. Extract Fish Centroid from heaviest contiguous cyan cluster
    min_fish_row_cols = 2 if frame_width >= 20 else 1
    min_fish_pixels = max(5, int(0.011 * fh))
    fish_clusters = find_contiguous_1d_clusters(fish_row_counts, min_row_weight=min_fish_row_cols, max_gap=2)
    valid_fish = [c for c in fish_clusters if c[2] >= min_fish_pixels]
    if not valid_fish and min_fish_row_cols > 1:
        fish_clusters = find_contiguous_1d_clusters(fish_row_counts, min_row_weight=1, max_gap=2)
        valid_fish = [c for c in fish_clusters if c[2] >= max(3, min_fish_pixels // 2)]

    fish_span: Optional[Tuple[int, int]] = None
    if valid_fish:
        best_fish = max(valid_fish, key=lambda c: c[2])
        f_start, f_end, _ = best_fish
        fish_span = (f_start, f_end)
        total_w = 0.0
        weighted_y = 0.0
        for y in range(f_start, f_end + 1):
            w = fish_row_counts[y]
            if w > 0:
                weighted_y += y * w
                total_w += w
        if total_w > 0:
            reading.fish_y = weighted_y / total_w

    # 2. Extract White Catch Bar bounds while filtering thin track borders
    peak_w = max(white_row_counts) if white_row_counts else 0
    min_peak = max(4, int(frame_width * 0.08))
    if peak_w < min_peak:
        return reading

    bar_row_thresh = max(4, int(peak_w * 0.35))
    raw_clusters = find_contiguous_1d_clusters(white_row_counts, min_row_weight=bar_row_thresh, max_gap=3)
    if not raw_clusters:
        return reading

    # Merge two adjacent white bar clusters if separated strictly by an overlapping fish icon
    merged: List[Tuple[int, int, int]] = [raw_clusters[0]]
    max_fish_bridge = max(12, int(0.12 * fh))
    for s0, s1, w in raw_clusters[1:]:
        p0, p1, pw = merged[-1]
        gap = s0 - p1 - 1
        if gap <= max_fish_bridge and fish_span is not None:
            if fish_span[0] <= s0 and fish_span[1] >= p1:
                merged[-1] = (p0, s1, pw + w)
                continue
        merged.append((s0, s1, w))

    return _finalize_bar_bounds(reading, merged, fh, fish_span, typical_bar_h)


def _finalize_bar_bounds(
    reading: MeterReading,
    merged: List[Tuple[int, int, int]],
    fh: int,
    fish_span: Optional[Tuple[int, int]],
    typical_bar_h: Optional[float],
) -> MeterReading:
    min_bar_h = max(8, int(0.03 * fh))
    max_bar_h = int(0.55 * fh)
    plausible = [c for c in merged if min_bar_h <= (c[1] - c[0] + 1) <= max_bar_h]
    if not plausible:
        plausible = [c for c in merged if (c[1] - c[0] + 1) >= 4]
    if not plausible:
        return reading

    best_bar = max(plausible, key=lambda c: (c[2], c[1] - c[0]))
    b_top = float(best_bar[0])
    b_bot = float(best_bar[1])

    raw_h = b_bot - b_top + 1.0
    if typical_bar_h is not None and typical_bar_h > 10.0 and fish_span is not None and raw_h < 0.85 * typical_bar_h:
        f_top, f_bot = fish_span
        near_top = abs(f_bot - b_top) <= 6 or (f_top <= b_top <= f_bot)
        near_bot = abs(f_top - b_bot) <= 6 or (f_top <= b_bot <= f_bot)
        if near_top and not near_bot:
            b_top = max(0.0, b_bot - typical_bar_h + 1.0)
        elif near_bot and not near_top:
            b_bot = min(float(fh - 1), b_top + typical_bar_h - 1.0)

    reading.bar_top = b_top
    reading.bar_bottom = b_bot
    reading.bar_height = b_bot - b_top + 1.0
    reading.bar_center = 0.5 * (b_top + b_bot)
    return reading


class BarController:
    """
    Dual-regime controller for steady-velocity BTD6 catch bars:
    1. Calm Hover Regime (slow/stationary fish): wide center comfort hysteresis
       and 110ms minimum dwell so hover pulses stay smooth instead of jittering.
    2. Quick Pattern / Dash Regime (fast motion, edge risk, or predicted turn):
       drops dwell to 28ms (0ms on urgent edge risk), narrows band, and applies
       bounded lead anchored directly to live `fish_y`.
    """

    def __init__(
        self,
        fast_vel_threshold: float = 0.55,
        fast_band: float = 0.022,
        fast_dwell_sec: float = 0.048,
        hover_band_frac: float = 0.32,
        hover_dwell_sec: float = 0.110,
        urgent_edge_frac: float = 0.42,
        reactive_lead_sec: float = 0.040,
        max_fish_vel: float = 6.5,
    ):
        self.fast_vel_threshold = fast_vel_threshold
        self.fast_band = fast_band
        self.fast_dwell_sec = fast_dwell_sec
        self.hover_band_frac = hover_band_frac
        self.hover_dwell_sec = hover_dwell_sec
        self.urgent_edge_frac = urgent_edge_frac
        self.reactive_lead_sec = reactive_lead_sec
        self.max_fish_vel = max_fish_vel

        self.holding: bool = False
        self.prev_fish_y: Optional[float] = None
        self.prev_time: Optional[float] = None
        self.last_toggle_time: float = -1.0
        self.toggle_count: int = 0
        self.fish_vel: float = 0.0

    def reset(self) -> None:
        self.holding = False
        self.prev_fish_y = None
        self.prev_time = None
        self.last_toggle_time = -1.0
        self.toggle_count = 0
        self.fish_vel = 0.0

    def update(
        self,
        bar_y: float,
        fish_y: float,
        now: float,
        pattern_hint: Optional[Tuple[float, float, float]] = None,
        bar_height: float = 0.20,
    ) -> bool:
        """
        Compute next mouse hold state given normalized (bar_y, fish_y) in [0.0, 1.0],
        optional differential `pattern_hint = (delta_fut, v_plan, confidence)`, and `bar_height`.
        """
        if self.prev_time is not None and self.prev_fish_y is not None:
            dt = _clamp(now - self.prev_time, 0.002, 0.10)
            inst_fv = _clamp((fish_y - self.prev_fish_y) / dt, -self.max_fish_vel, self.max_fish_vel)
            alpha_f = dt / (0.022 + dt)
            self.fish_vel = (alpha_f * inst_fv) + ((1.0 - alpha_f) * self.fish_vel)
        else:
            self.fish_vel = 0.0

        self.prev_fish_y = fish_y
        self.prev_time = now

        bh = _clamp(bar_height, 0.06, 0.45)
        reactive_lead = _clamp(self.reactive_lead_sec * self.fish_vel, -0.28 * bh, 0.28 * bh)
        fast_mode = abs(self.fish_vel) >= self.fast_vel_threshold

        if pattern_hint is not None:
            delta_fut, v_plan, conf = pattern_hint
            c = _clamp(conf, 0.0, 1.0)
            pat_lead = _clamp(0.70 * delta_fut, -0.32 * bh, 0.32 * bh)
            lead = ((1.0 - c) * reactive_lead) + (c * pat_lead)
            fast_mode = fast_mode or (c > 0.35 and (abs(v_plan) >= self.fast_vel_threshold or abs(delta_fut) >= 0.03))
        else:
            lead = reactive_lead

        # Anchor strictly to live fish_y so bar never chases a stale ghost offset
        target_y = _clamp(fish_y + lead, 0.0, 1.0)
        off_center = abs(bar_y - fish_y)

        if fast_mode or off_center > (0.36 * bh):
            err = bar_y - target_y
            desired = True if err > self.fast_band else (False if err < -self.fast_band else self.holding)
            edge_urgent = off_center > (self.urgent_edge_frac * bh)
            if desired != self.holding:
                if edge_urgent or self.last_toggle_time < 0.0 or (now - self.last_toggle_time) >= self.fast_dwell_sec:
                    self.holding = desired
                    self.last_toggle_time = now
                    self.toggle_count += 1
        else:
            comfort = _clamp(self.hover_band_frac * bh, 0.024, 0.052)
            err = bar_y - fish_y
            desired = True if err > comfort else (False if err < -comfort else self.holding)
            if desired != self.holding:
                if self.last_toggle_time < 0.0 or (now - self.last_toggle_time) >= self.hover_dwell_sec:
                    self.holding = desired
                    self.last_toggle_time = now
                    self.toggle_count += 1

        return self.holding


# ---------------------------------------------------------------------------
# Fast Vectorized NumPy Vision Helpers (No Python list conversions on hot path)
# ---------------------------------------------------------------------------

def _get_numpy():
    import numpy as np
    return np


def _numpy_clusters_from_active(np: Any, counts_1d: Any, active_idx: Any, max_gap: int) -> List[Tuple[int, int, int]]:
    """Convert sorted active row indices into (start, end, total_weight) tuples without scanning zero rows."""
    n = len(active_idx)
    if n == 0:
        return []
    if n == 1:
        y = int(active_idx[0])
        return [(y, y, int(counts_1d[y]))]

    diffs = np.diff(active_idx)
    split_pts = np.flatnonzero(diffs > (max_gap + 1))

    clusters: List[Tuple[int, int, int]] = []
    start_pos = 0
    for sp in split_pts:
        s0 = int(active_idx[start_pos])
        s1 = int(active_idx[sp])
        w = int(counts_1d[s0 : s1 + 1].sum())
        clusters.append((s0, s1, w))
        start_pos = int(sp) + 1

    s0 = int(active_idx[start_pos])
    s1 = int(active_idx[-1])
    w = int(counts_1d[s0 : s1 + 1].sum())
    clusters.append((s0, s1, w))
    return clusters


def extract_meter_reading(
    frame_pixels: Any,
    profile: FishingProfile,
    typical_bar_h: Optional[float] = None,
    is_bgr: bool = False,
    allow_soft_active: bool = False,
) -> MeterReading:
    """
    Fast vectorized extraction of fish Y and white catch bar bounds.
    Accepts RGB (3-ch) or BGRA/BGR (3/4-ch when `is_bgr=True`) numpy arrays directly.
    """
    np = _get_numpy()
    arr = np.asarray(frame_pixels)
    if arr.ndim != 3 or arr.shape[0] < 4 or arr.shape[1] < 4:
        return MeterReading()

    fh, fw = arr.shape[:2]
    reading = MeterReading(frame_height=fh, frame_width=fw)

    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    fr, fg, fb = profile.fish_rgb
    ft = profile.fish_tol

    # Compute per-channel ranges directly in uint8/int16 to avoid copying all 3 channels into float/list
    c_r = arr[:, :, r_ch].astype(np.int16, copy=False)
    c_g = arr[:, :, g_ch].astype(np.int16, copy=False)
    c_b = arr[:, :, b_ch].astype(np.int16, copy=False)

    fish_mask = (np.abs(c_r - fr) <= ft) & (np.abs(c_g - fg) <= ft) & (np.abs(c_b - fb) <= ft)
    fish_row_counts = fish_mask.sum(axis=1)

    min_fish_row_cols = 2 if fw >= 20 else 1
    min_fish_pixels = max(5, int(0.011 * fh))
    active_fish = np.flatnonzero(fish_row_counts >= min_fish_row_cols)
    fish_clusters = _numpy_clusters_from_active(np, fish_row_counts, active_fish, max_gap=2)
    valid_fish = [c for c in fish_clusters if c[2] >= min_fish_pixels]

    if not valid_fish and min_fish_row_cols > 1:
        active_fish = np.flatnonzero(fish_row_counts >= 1)
        fish_clusters = _numpy_clusters_from_active(np, fish_row_counts, active_fish, max_gap=2)
        valid_fish = [c for c in fish_clusters if c[2] >= max(3, min_fish_pixels // 2)]

    # Only during an already-active reel fight: recover white-overlaid cyan fish icons
    # (R blended upward above fish_tol, while still rejecting blue pond water and white bar)
    if not valid_fish and allow_soft_active:
        soft_cyan_mask = (c_b >= 220) & (c_g >= 175) & ((c_b - c_r) >= 115)
        soft_counts = soft_cyan_mask.sum(axis=1)
        active_soft = np.flatnonzero(soft_counts >= min_fish_row_cols)
        soft_clusters = _numpy_clusters_from_active(np, soft_counts, active_soft, max_gap=2)
        valid_soft = [c for c in soft_clusters if c[2] >= max(4, min_fish_pixels // 2)]
        if valid_soft:
            valid_fish = valid_soft
            fish_row_counts = soft_counts

    fish_span: Optional[Tuple[int, int]] = None
    if valid_fish:
        best_fish = max(valid_fish, key=lambda c: c[2])
        f_start, f_end, total_w = best_fish
        fish_span = (f_start, f_end)
        if total_w > 0:
            ys_slice = np.arange(f_start, f_end + 1, dtype=np.float64)
            w_slice = fish_row_counts[f_start : f_end + 1]
            reading.fish_y = float(np.dot(ys_slice, w_slice) / total_w)

    # White bar mask directly on uint8 view (zero copy!)
    bm = profile.bar_min_rgb
    white_mask = (arr[:, :, 0] >= bm) & (arr[:, :, 1] >= bm) & (arr[:, :, 2] >= bm)
    white_row_counts = white_mask.sum(axis=1)

    peak_w = int(white_row_counts.max())
    min_peak = max(4, int(fw * 0.08))
    if peak_w < min_peak and allow_soft_active:
        bm_soft = max(175, bm - 25)
        white_mask = (arr[:, :, 0] >= bm_soft) & (arr[:, :, 1] >= bm_soft) & (arr[:, :, 2] >= bm_soft)
        white_row_counts = white_mask.sum(axis=1)
        peak_w = int(white_row_counts.max())
    if peak_w < min_peak:
        return reading

    bar_row_thresh = max(4, int(peak_w * 0.35))
    active_white = np.flatnonzero(white_row_counts >= bar_row_thresh)
    raw_clusters = _numpy_clusters_from_active(np, white_row_counts, active_white, max_gap=3)
    if not raw_clusters:
        return reading

    merged: List[Tuple[int, int, int]] = [raw_clusters[0]]
    max_fish_bridge = max(12, int(0.12 * fh))
    for s0, s1, w in raw_clusters[1:]:
        p0, p1, pw = merged[-1]
        gap = s0 - p1 - 1
        if gap <= max_fish_bridge:
            if fish_span is not None and fish_span[0] <= s0 and fish_span[1] >= p1:
                merged[-1] = (p0, s1, pw + w)
                continue
            if allow_soft_active and typical_bar_h is not None and typical_bar_h > 15.0:
                spanned_h = s1 - p0 + 1
                if (0.70 * typical_bar_h) <= spanned_h <= (1.35 * typical_bar_h):
                    merged[-1] = (p0, s1, pw + w)
                    continue
        merged.append((s0, s1, w))

    return _finalize_bar_bounds(reading, merged, fh, fish_span, typical_bar_h)


def has_color_in_frame(
    frame_pixels: Any,
    target_rgb: Tuple[int, int, int],
    tolerance: int = 25,
    min_pixels: int = 5,
    is_bgr: bool = False,
) -> Optional[Tuple[float, float]]:
    """Check if target_rgb appears cleanly in frame. Returns normalized centroid (nx, ny) or None."""
    np = _get_numpy()
    arr = np.asarray(frame_pixels)
    if arr.ndim != 3 or arr.size == 0:
        return None

    fh, fw = arr.shape[:2]
    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    tr, tg, tb = target_rgb
    mask = (
        (np.abs(arr[:, :, r_ch].astype(np.int16, copy=False) - tr) <= tolerance)
        & (np.abs(arr[:, :, g_ch].astype(np.int16, copy=False) - tg) <= tolerance)
        & (np.abs(arr[:, :, b_ch].astype(np.int16, copy=False) - tb) <= tolerance)
    )
    ys, xs = np.where(mask)
    if len(ys) < min_pixels:
        return None

    cx = float(np.mean(xs)) / fw
    cy = float(np.mean(ys)) / fh
    return (_clamp(cx, 0.0, 1.0), _clamp(cy, 0.0, 1.0))


def auto_detect_meter_in_frame(
    frame_pixels: Any,
    profile: FishingProfile,
    is_bgr: bool = False,
) -> Optional[Tuple[float, float, float, float]]:
    """
    Scan full BTD6 client frame to locate the active vertical fishing meter ROI.
    Combines narrow vertical white-bar geometry with cyan fish co-occurrence.
    """
    np = _get_numpy()
    arr = np.asarray(frame_pixels)
    if arr.ndim != 3 or arr.shape[0] < 40 or arr.shape[1] < 40:
        return None

    full_h, full_w = arr.shape[:2]
    stride = 2 if full_h >= 600 else 1
    ds = arr[::stride, ::stride]
    dh, dw = ds.shape[:2]

    y0_scan = int(0.04 * dh)
    y1_scan = int(0.88 * dh)
    x0_scan = int(0.15 * dw)
    x1_scan = int(0.92 * dw)

    sub = ds[y0_scan:y1_scan, x0_scan:x1_scan]
    sh, sw = sub.shape[:2]
    if sh < 20 or sw < 20:
        return None

    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    fr, fg, fb = profile.fish_rgb
    ft = profile.fish_tol
    fish_mask = (
        (np.abs(sub[:, :, r_ch].astype(np.int16, copy=False) - fr) <= ft)
        & (np.abs(sub[:, :, g_ch].astype(np.int16, copy=False) - fg) <= ft)
        & (np.abs(sub[:, :, b_ch].astype(np.int16, copy=False) - fb) <= ft)
    )

    bm = profile.bar_min_rgb
    white_mask = (sub[:, :, 0] >= bm) & (sub[:, :, 1] >= bm) & (sub[:, :, 2] >= bm)

    col_white = white_mask.sum(axis=0)
    min_col_white = max(6, int(0.035 * dh))
    max_col_white = int(0.40 * dh)

    candidate_cols = np.where((col_white >= min_col_white) & (col_white <= max_col_white))[0]
    if len(candidate_cols) == 0:
        return None

    strips: List[Tuple[int, int]] = []
    s_start = int(candidate_cols[0])
    s_prev = s_start
    for col in candidate_cols[1:]:
        c = int(col)
        if c - s_prev <= 2:
            s_prev = c
        else:
            strips.append((s_start, s_prev))
            s_start = c
            s_prev = c
    strips.append((s_start, s_prev))

    best_score = -1.0
    best_cx_ds: Optional[float] = None
    best_bar_w_ds: float = max(8.0, 0.03 * dh)
    best_bar_top_norm = 0.08
    best_bar_bot_norm = 0.76

    min_bar_w_ds = max(3, int(0.008 * dh))
    max_bar_w_ds = max(12, int(0.08 * dh))

    for sx0, sx1 in strips:
        strip_w = sx1 - sx0 + 1
        if strip_w < min_bar_w_ds or strip_w > max_bar_w_ds:
            continue

        pad = max(4, strip_w)
        lx0 = max(0, sx0 - pad)
        lx1 = min(sw, sx1 + pad + 1)
        patch = sub[:, lx0:lx1]

        reading = extract_meter_reading(patch, profile, is_bgr=is_bgr)
        if reading.bar_center is None or reading.bar_height is None:
            continue

        bt = int(reading.bar_top)
        bb = int(reading.bar_bottom) + 1
        margin = max(4, strip_w // 2 + 2)
        left_mx0 = max(0, sx0 - margin)
        left_mx1 = sx0
        right_mx0 = sx1 + 1
        right_mx1 = min(sw, sx1 + 1 + margin)

        left_white_frac = float(white_mask[bt:bb, left_mx0:left_mx1].mean()) if left_mx1 > left_mx0 else 0.0
        right_white_frac = float(white_mask[bt:bb, right_mx0:right_mx1].mean()) if right_mx1 > right_mx0 else 0.0
        if left_white_frac > 0.45 or right_white_frac > 0.45:
            continue

        if reading.fish_y is None:
            continue

        fish_score = float(fish_mask[:, lx0:lx1].sum())
        score = reading.bar_height + min(fish_score * 2.0, 200.0)
        if score > best_score:
            best_score = score
            best_cx_ds = x0_scan + 0.5 * (sx0 + sx1)
            best_bar_w_ds = float(strip_w)
            best_bar_top_norm = (y0_scan + bt) / dh
            best_bar_bot_norm = (y0_scan + bb) / dh

    if best_cx_ds is None:
        return None

    cx_norm = best_cx_ds / dw
    bar_w_norm = (best_bar_w_ds * stride) / full_w
    roi_nw = _clamp(max(bar_w_norm * 3.0, 0.115 * (full_h / full_w)), 0.045, 0.24)
    nx = _clamp(cx_norm - (roi_nw * 0.5), 0.0, 1.0 - roi_nw)

    ny = _clamp(min(0.08, best_bar_top_norm - 0.05), 0.03, 0.80)
    bot_y = _clamp(max(0.76, best_bar_bot_norm + 0.05), ny + 0.20, 0.90)
    nh = round(bot_y - ny, 4)
    return (round(nx, 4), round(ny, 4), round(roi_nw, 4), nh)


def auto_detect_cast_button_in_frame(
    frame_pixels: Any,
    profile: FishingProfile,
    is_bgr: bool = False,
) -> Optional[Tuple[float, float, Tuple[float, float, float, float]]]:
    """Detect the orange Cast button (RGB ~ [255, 162, 0]) in the lower region of the BTD6 frame."""
    np = _get_numpy()
    arr = np.asarray(frame_pixels)
    if arr.ndim != 3 or arr.shape[0] < 40 or arr.shape[1] < 40:
        return None

    full_h, full_w = arr.shape[:2]
    stride = 2 if full_h >= 600 else 1
    ds = arr[::stride, ::stride]
    dh, dw = ds.shape[:2]

    y0 = int(0.65 * dh)
    y1 = int(0.95 * dh)
    x0 = int(0.25 * dw)
    x1 = int(0.85 * dw)
    sub = ds[y0:y1, x0:x1]
    if sub.size == 0:
        return None

    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    cr, cg, cb = profile.cast_rgb
    ct = profile.cast_tol
    mask = (
        (np.abs(sub[:, :, r_ch].astype(np.int16, copy=False) - cr) <= ct)
        & (np.abs(sub[:, :, g_ch].astype(np.int16, copy=False) - cg) <= ct)
        & (np.abs(sub[:, :, b_ch].astype(np.int16, copy=False) - cb) <= ct)
    )

    total = int(mask.sum())
    min_pixels = max(25, int(0.00018 * dw * dh))
    if total < min_pixels:
        return None

    row_sum = mask.sum(axis=1)
    peak_y_rel = int(np.argmax(row_sum))
    active_r = np.flatnonzero(row_sum >= max(4, int(row_sum[peak_y_rel] * 0.25)))
    row_clusters = _numpy_clusters_from_active(np, row_sum, active_r, max_gap=2)
    if not row_clusters:
        return None
    best_ry0, best_ry1, _ = max(row_clusters, key=lambda c: c[2])

    band = mask[best_ry0 : best_ry1 + 1, :]
    col_sum = band.sum(axis=0)
    peak_x_rel = int(np.argmax(col_sum))
    active_c = np.flatnonzero(col_sum >= max(2, int(col_sum[peak_x_rel] * 0.25)))
    col_clusters = _numpy_clusters_from_active(np, col_sum, active_c, max_gap=3)
    if not col_clusters:
        return None
    best_cx0, best_cx1, cluster_mass = max(col_clusters, key=lambda c: c[2])
    if cluster_mass < min_pixels:
        return None

    cy_norm = (y0 + 0.5 * (best_ry0 + best_ry1)) / dh
    cx_norm = (x0 + 0.5 * (best_cx0 + best_cx1)) / dw
    bw_norm = max(0.03, ((best_cx1 - best_cx0 + 1) * 0.6) / dw)
    bh_norm = max(0.03, ((best_ry1 - best_ry0 + 1) * 1.4) / dh)

    roi_nx = _clamp(cx_norm - bw_norm * 0.5, 0.0, 1.0 - bw_norm)
    roi_ny = _clamp(cy_norm - bh_norm * 0.5, 0.0, 1.0 - bh_norm)
    return (
        round(_clamp(cx_norm, 0.0, 1.0), 4),
        round(_clamp(cy_norm, 0.0, 1.0), 4),
        (round(roi_nx, 4), round(roi_ny, 4), round(bw_norm, 4), round(bh_norm, 4)),
    )


def parse_catch_card_text(raw_text: str) -> Tuple[Optional[str], Optional[float], bool]:
    """
    Parse OCR text from the BTD6 catch summary overlay (e.g. 'BLIone\\nWEIGHT: 0.02KG . 280').
    Returns (fish_name_upper, weight_kg, is_catch_card).
    """
    if not raw_text:
        return None, None, False

    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return None, None, False

    weight_kg: Optional[float] = None
    weight_line_idx: Optional[int] = None

    for idx, ln in enumerate(lines):
        # Handle slight stylized font OCR variance in WEIGHT (e.g. WeIGHT / WCIGHT) and decimals + KG
        m_kw = re.search(r"(?:W[AEICO0][I1L]?GHT|WEIGHT)\s*:?\s*(\d+(?:[.,]\d+)?)", ln, re.I)
        if m_kw:
            weight_line_idx = idx
            try:
                weight_kg = float(m_kw.group(1).replace(",", "."))
            except ValueError:
                pass
            break
        m_kg = re.search(r"(\d+(?:[.,]\d+)?)\s*KG\b", ln, re.I)
        if m_kg:
            weight_line_idx = idx
            try:
                weight_kg = float(m_kg.group(1).replace(",", "."))
            except ValueError:
                pass
            break

    is_catch_card = weight_line_idx is not None
    skip_words = {"WEIGHT", "KG", "NEW", "RECORD", "CAUGHT", "CLICK", "TAP", "CONTINUE"}

    def _clean_species_candidate(text: str) -> Optional[str]:
        cleaned = re.sub(r"[^A-Za-z0-9 '\-]", " ", text)
        # Drop isolated trailing/leading digits or single noise chars (e.g. banana count)
        tokens = [tok for tok in cleaned.split() if len(tok) >= 2 or tok.isalpha()]
        while tokens and tokens[-1].isdigit():
            tokens.pop()
        while tokens and tokens[0].isdigit():
            tokens.pop(0)
        joined = " ".join(tokens).strip()
        alpha_count = sum(1 for c in joined if c.isalpha())
        if alpha_count < 3:
            return None
        upper = joined.upper()
        if any(bad in upper for bad in ("WEIGHT", "WCIGHT")):
            return None
        if upper in skip_words:
            return None
        return upper

    fish_name: Optional[str] = None
    if weight_line_idx is not None:
        for i in range(weight_line_idx - 1, -1, -1):
            cand = _clean_species_candidate(lines[i])
            if cand:
                fish_name = cand
                break

    return fish_name, weight_kg, is_catch_card


def _ocr_white_text_crop(
    sub_arr: Any,
    is_bgr: bool,
    tesseract_cmd: Optional[str] = None,
) -> Tuple[Optional[str], Optional[float], bool]:
    """Extract white-outlined overlay glyphs inside sub_arr and run Tesseract OCR."""
    np = _get_numpy()
    sh, sw = sub_arr.shape[:2]
    if sh < 20 or sw < 20:
        return None, None, False

    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    white = (sub_arr[:, :, r_ch] >= 218) & (sub_arr[:, :, g_ch] >= 218) & (sub_arr[:, :, b_ch] >= 218)
    w_count = int(white.sum())
    if w_count < 85 or w_count > int(0.35 * sh * sw):
        return None, None, False

    ys, xs = np.where(white)
    cy0 = max(0, int(ys.min()) - 12)
    cy1 = min(sh, int(ys.max()) + 13)
    cx0 = max(0, int(xs.min()) - 12)
    cx1 = min(sw, int(xs.max()) + 13)
    if (cy1 - cy0) > int(0.75 * sh) and (cx1 - cx0) > int(0.85 * sw):
        return None, None, False

    cropped_white = white[cy0:cy1, cx0:cx1]
    ocr_img = np.where(cropped_white, np.uint8(0), np.uint8(255))

    try:
        import pytesseract
        if tesseract_cmd and os.path.exists(tesseract_cmd):
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        elif shutil.which("tesseract"):
            pytesseract.pytesseract.tesseract_cmd = shutil.which("tesseract")

        tess_cfg = r"--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.:-' "
        raw_text = pytesseract.image_to_string(ocr_img, config=tess_cfg, timeout=1.5)
        return parse_catch_card_text(raw_text)
    except Exception as e:
        logger.warning(f"Catch card OCR error: {e}")
        return None, None, False


def read_catch_card_in_frame(
    frame_pixels: Any,
    is_bgr: bool = False,
    tesseract_cmd: Optional[str] = None,
) -> Tuple[Optional[str], Optional[float], bool]:
    """
    Isolate white outlined display text from the center catch overlay and OCR fish name + weight.
    Tries tight center banner crop first to exclude bright pond/HUD highlights, then widens if needed.
    """
    np = _get_numpy()
    arr = np.asarray(frame_pixels)
    if arr.ndim != 3 or arr.shape[0] < 60 or arr.shape[1] < 60:
        return None, None, False

    fh, fw = arr.shape[:2]
    primary = arr[int(0.18 * fh) : int(0.70 * fh), int(0.18 * fw) : int(0.84 * fw)]
    r_ch, g_ch, b_ch = (2, 1, 0) if is_bgr else (0, 1, 2)
    p_white = (
        (primary[:, :, r_ch] >= 218)
        & (primary[:, :, g_ch] >= 218)
        & (primary[:, :, b_ch] >= 218)
    )
    p_sum = int(p_white.sum())
    name: Optional[str] = None
    weight: Optional[float] = None
    is_card = False

    if p_sum >= 85:
        name, weight, is_card = _ocr_white_text_crop(primary, is_bgr=is_bgr, tesseract_cmd=tesseract_cmd)
        if is_card and name:
            return name, weight, True

    # If primary missed or saw WEIGHT without species name, widen vertically/horizontally
    if (is_card and not name) or p_sum < 85:
        fallback = arr[int(0.10 * fh) : int(0.78 * fh), int(0.10 * fw) : int(0.90 * fw)]
        fb_name, fb_weight, fb_card = _ocr_white_text_crop(
            fallback, is_bgr=is_bgr, tesseract_cmd=tesseract_cmd
        )
        if fb_card and fb_name:
            return fb_name, fb_weight if fb_weight is not None else weight, True
        if fb_card and not is_card:
            return fb_name, fb_weight, True

    return name, weight, is_card


class FastMouseController:
    """Zero-sleep Win32 SendInput left mouse controller for >120 Hz tracking loops."""

    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004

    def __init__(self):
        self.is_holding: bool = False
        self._is_windows = sys.platform == "win32"
        self._input_cls = None
        if self._is_windows:
            self._init_win32()

    def _init_win32(self) -> None:
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", ctypes.c_ulong),
                ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", MOUSEINPUT),
                ("ki", KEYBDINPUT),
                ("hi", HARDWAREINPUT),
            ]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("u", _INPUT_UNION),
            ]

        u32 = ctypes.windll.user32
        u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u32.SetCursorPos.restype = ctypes.c_bool
        u32.SendInput.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        u32.SendInput.restype = ctypes.c_uint

        self._input_cls = INPUT

    def _set_cursor_pos_fast(self, x: int, y: int) -> None:
        if self._is_windows:
            ctypes.windll.user32.SetCursorPos(int(x), int(y))
            return
        import pyautogui
        prev_pause = pyautogui.PAUSE
        pyautogui.PAUSE = 0.0
        try:
            pyautogui.moveTo(int(x), int(y))
        finally:
            pyautogui.PAUSE = prev_pause

    def _send_button_flag(self, flags: int) -> None:
        if self._is_windows and self._input_cls is not None:
            inp = self._input_cls()
            inp.type = 0  # INPUT_MOUSE
            inp.mi.dwFlags = flags
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(self._input_cls))
            return

        import pyautogui
        prev_pause = pyautogui.PAUSE
        pyautogui.PAUSE = 0.0
        try:
            if flags == self.MOUSEEVENTF_LEFTDOWN:
                pyautogui.mouseDown()
            else:
                pyautogui.mouseUp()
        finally:
            pyautogui.PAUSE = prev_pause

    def set_hold(self, hold: bool) -> None:
        if hold == self.is_holding:
            return
        if hold:
            self._send_button_flag(self.MOUSEEVENTF_LEFTDOWN)
            self.is_holding = True
        else:
            self._send_button_flag(self.MOUSEEVENTF_LEFTUP)
            self.is_holding = False

    def force_release(self) -> None:
        """Unconditionally send mouse-up to guarantee button is never stuck pressed."""
        self._send_button_flag(self.MOUSEEVENTF_LEFTUP)
        self.is_holding = False

    def move_to(self, screen_pos: Tuple[int, int]) -> None:
        self._set_cursor_pos_fast(screen_pos[0], screen_pos[1])

    def click(self, screen_pos: Optional[Tuple[int, int]] = None, hold_sec: float = 0.05) -> None:
        self.force_release()
        if screen_pos is not None:
            self.move_to(screen_pos)
            time.sleep(0.015)
        self.set_hold(True)
        time.sleep(hold_sec)
        self.set_hold(False)


class _Win32BitBltGrabber:
    """
    Persistent GDI Desktop DC BitBlt grabber with cached DIBSection buffer.
    Captures cropped regions in ~1-3 ms with zero per-frame allocations.
    """

    SRCCOPY = 0x00CC0020
    DIB_RGB_COLORS = 0

    def __init__(self):
        self._u32 = ctypes.windll.user32
        self._gdi = ctypes.windll.gdi32
        self._setup_signatures()
        self._screen_dc = self._u32.GetDC(None)
        self._mem_dc = self._gdi.CreateCompatibleDC(self._screen_dc) if self._screen_dc else None
        self._hbmp = None
        self._old_obj = None
        self._buf_w = 0
        self._buf_h = 0
        self._ctype_buf = None
        self._np_view = None
        self._verified_nonblack = False
        self._blank_streak = 0

    def _setup_signatures(self) -> None:
        u32, gdi = self._u32, self._gdi
        u32.GetDC.argtypes = [ctypes.c_void_p]
        u32.GetDC.restype = ctypes.c_void_p
        u32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        u32.ReleaseDC.restype = ctypes.c_int

        gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi.DeleteDC.argtypes = [ctypes.c_void_p]
        gdi.DeleteDC.restype = ctypes.c_bool
        gdi.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_ulong,
        ]
        gdi.CreateDIBSection.restype = ctypes.c_void_p
        gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.SelectObject.restype = ctypes.c_void_p
        gdi.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi.DeleteObject.restype = ctypes.c_bool
        gdi.BitBlt.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
        ]
        gdi.BitBlt.restype = ctypes.c_bool

    def _ensure_dib(self, w: int, h: int) -> bool:
        if self._hbmp is not None and self._buf_w == w and self._buf_h == h:
            return True

        self._release_dib()
        if not self._mem_dc:
            return False

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_ulong),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", ctypes.c_ushort),
                ("biBitCount", ctypes.c_ushort),
                ("biCompression", ctypes.c_ulong),
                ("biSizeImage", ctypes.c_ulong),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", ctypes.c_ulong),
                ("biClrImportant", ctypes.c_ulong),
            ]

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # Negative height -> top-down BGRA rows
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbmp = self._gdi.CreateDIBSection(
            self._mem_dc, ctypes.byref(bmi), self.DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
        )
        if not hbmp or not bits_ptr.value:
            return False

        self._old_obj = self._gdi.SelectObject(self._mem_dc, hbmp)
        self._hbmp = hbmp
        self._buf_w = w
        self._buf_h = h

        np = _get_numpy()
        arr_type = ctypes.c_ubyte * (w * h * 4)
        self._ctype_buf = arr_type.from_address(bits_ptr.value)
        self._np_view = np.frombuffer(self._ctype_buf, dtype=np.uint8).reshape((h, w, 4))
        return True

    def _release_dib(self) -> None:
        if self._mem_dc and self._old_obj:
            self._gdi.SelectObject(self._mem_dc, self._old_obj)
            self._old_obj = None
        if self._hbmp:
            self._gdi.DeleteObject(self._hbmp)
            self._hbmp = None
        self._ctype_buf = None
        self._np_view = None
        self._buf_w = 0
        self._buf_h = 0

    def grab_bgra(self, rx: int, ry: int, rw: int, rh: int) -> Optional[Any]:
        if rw <= 0 or rh <= 0 or not self._screen_dc or not self._ensure_dib(rw, rh):
            return None

        ok = self._gdi.BitBlt(
            self._mem_dc, 0, 0, rw, rh, self._screen_dc, rx, ry, self.SRCCOPY
        )
        if not ok or self._np_view is None:
            return None

        if not self._verified_nonblack:
            np = _get_numpy()
            if np.any(self._np_view[:, :, :3]):
                self._verified_nonblack = True
                self._blank_streak = 0
            else:
                self._blank_streak += 1
                return None

        return self._np_view

    def close(self) -> None:
        self._release_dib()
        if self._mem_dc:
            self._gdi.DeleteDC(self._mem_dc)
            self._mem_dc = None
        if self._screen_dc:
            self._u32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None


class FishingScreenGrabber:
    """
    Multi-monitor live DWM desktop frame grabber.
    Uses cached Win32 BitBlt on Windows (returns zero-copy BGRA) with automatic
    fallback to PIL ImageGrab across any multi-monitor/DPI configuration.
    """

    def __init__(self, coord_mapper: CoordinateMapper):
        self.coord_mapper = coord_mapper
        self._bitblt: Optional[_Win32BitBltGrabber] = (
            _Win32BitBltGrabber() if sys.platform == "win32" else None
        )
        self._bitblt_disabled = False

    def close(self) -> None:
        if self._bitblt is not None:
            self._bitblt.close()
            self._bitblt = None

    def grab_frame(
        self, norm_roi: Optional[Tuple[float, float, float, float]] = None
    ) -> Tuple[Optional[Any], bool]:
        """
        Capture region pixels. Returns (array, is_bgr).
        Using `is_bgr=True` avoids channel-reorder memory copy on BitBlt BGRA buffers.
        """
        if norm_roi is None:
            rx = self.coord_mapper.left
            ry = self.coord_mapper.top
            rw = self.coord_mapper.width
            rh = self.coord_mapper.height
        else:
            rx, ry, rw, rh = self.coord_mapper.norm_rect_to_screen(*norm_roi)

        if self._bitblt is not None and not self._bitblt_disabled:
            bgra = self._bitblt.grab_bgra(rx, ry, rw, rh)
            if bgra is not None:
                return bgra, True
            if self._bitblt._blank_streak >= 3:
                logger.debug("BitBlt returned blank frames; switching to ImageGrab fallback.")
                self._bitblt_disabled = True
                self.close()

        from PIL import ImageGrab
        np = _get_numpy()
        bbox = (rx, ry, rx + rw, ry + rh)
        try:
            pil_img = ImageGrab.grab(bbox=bbox, all_screens=True)
            arr = np.asarray(pil_img)
            if arr.ndim == 3 and arr.shape[2] >= 3:
                return arr[:, :, :3], False
        except Exception:
            try:
                pil_img = ImageGrab.grab(all_screens=True)
                full_arr = np.asarray(pil_img)
                vx = ctypes.windll.user32.GetSystemMetrics(76) if os.name == "nt" else 0
                vy = ctypes.windll.user32.GetSystemMetrics(77) if os.name == "nt" else 0
                rel_x = max(0, rx - vx)
                rel_y = max(0, ry - vy)
                crop = full_arr[rel_y : rel_y + rh, rel_x : rel_x + rw, :3]
                if crop.size > 0:
                    return crop, False
            except Exception as e:
                logger.debug(f"Screen grab failed: {e}")
        return None, False

    def grab_rgb(self, norm_roi: Optional[Tuple[float, float, float, float]] = None) -> Optional[Any]:
        """Compatibility helper returning RGB array."""
        frame, is_bgr = self.grab_frame(norm_roi=norm_roi)
        if frame is None:
            return None
        return frame[:, :, 2::-1] if is_bgr else frame


class FishingBot:
    """
    Full-lifecycle BTD6 Legends fishing bot with fast BitBlt capture,
    trajectory pattern logging, online loop prediction, and F9/F12 hotkeys.
    """

    CALIBRATION_FILE = "fishing_calibration.json"

    def __init__(
        self,
        profile: Optional[FishingProfile] = None,
        window_mgr: Optional[WindowManager] = None,
        coord_mapper: Optional[CoordinateMapper] = None,
        mouse: Optional[FastMouseController] = None,
        grabber: Optional[FishingScreenGrabber] = None,
        pattern_library: Optional[PatternLibrary] = None,
        calibration_path: str = CALIBRATION_FILE,
    ):
        self.calibration_path = calibration_path
        self._has_saved_calibration = profile is not None
        if profile is not None:
            self.profile = profile
        elif os.path.exists(calibration_path):
            logger.info(f"Loaded saved fishing calibration from '{calibration_path}'.")
            self.profile = FishingProfile.from_json(calibration_path)
            self._has_saved_calibration = True
        else:
            self.profile = FishingProfile()

        self.window_mgr = window_mgr or WindowManager()
        self.coord_mapper = coord_mapper or CoordinateMapper()
        self.mouse = mouse or FastMouseController()
        self.grabber = grabber or FishingScreenGrabber(self.coord_mapper)
        self._tesseract_cmd: str = self.profile.tesseract_cmd or Config().tesseract_cmd
        self._pending_catch: Optional[Dict[str, Any]] = None
        self._resumed_active_meter: bool = False
        self.controller = BarController(
            fast_vel_threshold=self.profile.fast_vel_threshold,
            fast_band=self.profile.fast_band,
            fast_dwell_sec=self.profile.fast_dwell_sec,
            hover_band_frac=self.profile.hover_band_frac,
            hover_dwell_sec=self.profile.hover_dwell_sec,
            urgent_edge_frac=self.profile.urgent_edge_frac,
            reactive_lead_sec=self.profile.reactive_lead_sec,
            max_fish_vel=self.profile.max_fish_vel,
        )
        self.pattern_library = pattern_library or PatternLibrary(base_dir=self.profile.patterns_dir)
        self.predictor = OnlinePatternPredictor(self.pattern_library)

        self.state = FishingState.SCANNING
        self.fish_caught = 0
        self.typical_bar_h: Optional[float] = None
        self.last_catch_overlap_pct: float = 0.0
        self.last_catch_hz: float = 0.0
        self._is_paused = False
        self._is_running = False

        self.hotkeys = HotkeyListener(
            on_pause_toggle=self.toggle_pause,
            on_stop=self.stop,
        )

    def toggle_pause(self) -> None:
        self._is_paused = not self._is_paused
        if self._is_paused:
            self.mouse.force_release()
        status = "PAUSED" if self._is_paused else "RESUMED"
        logger.info(f"== FISHING {status} by user (F9) ==")

    def stop(self) -> None:
        logger.info("== FISHING STOPPED by user (F12) ==")
        self._is_running = False
        self.mouse.force_release()

    def sync_window(self) -> Tuple[int, int, int, int]:
        rect = self.window_mgr.get_client_rect()
        self.coord_mapper.update_client_rect(rect)
        return rect

    def _ensure_safe_cursor_in_window(self) -> None:
        import pyautogui

        bx_norm, by_norm = (
            self.profile.button_pos_norm
            if self.profile.button_pos_norm is not None
            else aspect_button_fallback_norm(self.coord_mapper.width, self.coord_mapper.height)
        )
        cx, cy = pyautogui.position()
        left = self.coord_mapper.left
        top = self.coord_mapper.top
        right = left + self.coord_mapper.width
        bottom = top + self.coord_mapper.height

        pad_x = max(10, int(self.coord_mapper.width * 0.05))
        pad_y = max(10, int(self.coord_mapper.height * 0.05))
        in_bounds = (left + pad_x <= cx <= right - pad_x) and (top + pad_y <= cy <= bottom - pad_y)
        if not in_bounds:
            target = self.coord_mapper.norm_to_screen(bx_norm, by_norm)
            self.mouse.move_to(target)

    def _active_meter_roi(self) -> Tuple[float, float, float, float]:
        if self.profile.meter_roi_norm is not None:
            return self.profile.meter_roi_norm
        if self.profile.button_pos_norm is not None:
            return meter_roi_from_button_norm(
                self.profile.button_pos_norm[0],
                self.coord_mapper.width,
                self.coord_mapper.height,
            )
        return aspect_meter_fallback_norm(self.coord_mapper.width, self.coord_mapper.height)

    def _active_button_roi(self) -> Tuple[float, float, float, float]:
        if self.profile.button_roi_norm is not None:
            return self.profile.button_roi_norm
        bx, by = (
            self.profile.button_pos_norm
            if self.profile.button_pos_norm is not None
            else aspect_button_fallback_norm(self.coord_mapper.width, self.coord_mapper.height)
        )
        return (_clamp(bx - 0.03, 0.0, 0.94), _clamp(by - 0.025, 0.0, 0.95), 0.06, 0.05)

    def _calibrate_meter_from_full_frame(self) -> bool:
        frame, is_bgr = self.grabber.grab_frame(norm_roi=None)
        if frame is None:
            return False
        detected = auto_detect_meter_in_frame(frame, self.profile, is_bgr=is_bgr)
        if detected is not None:
            self.profile.meter_roi_norm = detected
            logger.info(f"Auto-calibrated fishing meter ROI (norm): {detected}")
            return True
        return False

    def _calibrate_button_from_full_frame(self) -> bool:
        frame, is_bgr = self.grabber.grab_frame(norm_roi=None)
        if frame is None:
            return False
        detected = auto_detect_cast_button_in_frame(frame, self.profile, is_bgr=is_bgr)
        if detected is not None:
            bx, by, broi = detected
            self.profile.button_pos_norm = (bx, by)
            self.profile.button_roi_norm = broi
            logger.info(f"Auto-calibrated Cast button at norm=({bx:.3f}, {by:.3f})")
            return True
        return False

    def catch_fish(self) -> bool:
        """
        High-frequency catch loop with pattern recognition & horizon anticipation.
        Logs every trajectory cleanly to PatternLibrary on completion.
        """
        self.controller.reset()
        self.predictor.reset()
        self.typical_bar_h = None
        self._pending_catch = None
        self._ensure_safe_cursor_in_window()

        roi_norm = self._active_meter_roi()
        catch_start_ts = time.perf_counter()
        last_valid_ts = catch_start_ts
        last_bar_ts = catch_start_ts
        last_seen_bar = False
        active_frames = 0
        on_target_frames = 0

        roi_track_top = 0.0
        roi_track_bot = 1.0
        track_calibrated = False
        recorded_samples: List[Tuple[float, float]] = []
        miss_fish_frames = 0
        miss_bar_frames = 0
        full_rescan_used = False
        exit_reason = "stopped"

        try:
            while self._is_running:
                if self._is_paused:
                    self.mouse.force_release()
                    time.sleep(0.1)
                    now_res = time.perf_counter()
                    last_valid_ts = now_res
                    self.controller.prev_time = None
                    continue

                tick_start = time.perf_counter()
                frame, is_bgr = self.grabber.grab_frame(norm_roi=roi_norm)
                if frame is None:
                    time.sleep(0.01)
                    continue

                reading = extract_meter_reading(
                    frame,
                    self.profile,
                    typical_bar_h=self.typical_bar_h,
                    is_bgr=is_bgr,
                    allow_soft_active=last_seen_bar,
                )
                fh = reading.frame_height

                if reading.fish_y is not None and reading.bar_center is not None and fh > 0:
                    last_valid_ts = tick_start
                    last_bar_ts = tick_start
                    last_seen_bar = True
                    full_rescan_used = False
                    miss_fish_frames = 0
                    miss_bar_frames = 0
                    active_frames += 1

                    if reading.bar_height is not None and reading.bar_top is not None and reading.bar_bottom is not None:
                        fish_clear = (reading.fish_y < reading.bar_top - 4) or (reading.fish_y > reading.bar_bottom + 4)
                        if fish_clear or self.typical_bar_h is None:
                            if self.typical_bar_h is None:
                                self.typical_bar_h = reading.bar_height
                            else:
                                self.typical_bar_h = (0.15 * reading.bar_height) + (0.85 * self.typical_bar_h)

                        if reading.bar_top <= reading.fish_y <= reading.bar_bottom:
                            on_target_frames += 1

                        top_frac = reading.bar_top / fh
                        bot_frac = reading.bar_bottom / fh
                        if not track_calibrated:
                            roi_track_top = min(top_frac, 0.11)
                            roi_track_bot = max(bot_frac, 0.89)
                            track_calibrated = True
                        else:
                            roi_track_top = min(roi_track_top, top_frac)
                            roi_track_bot = max(roi_track_bot, bot_frac)

                    span = max(0.20, roi_track_bot - roi_track_top)
                    norm_bar_y = _clamp(((reading.bar_center / fh) - roi_track_top) / span, 0.0, 1.0)
                    norm_fish_y = _clamp(((reading.fish_y / fh) - roi_track_top) / span, 0.0, 1.0)
                    bar_px_h = self.typical_bar_h if self.typical_bar_h else (reading.bar_height or (0.16 * fh * span))
                    bar_h_norm = _clamp(bar_px_h / (fh * span), 0.06, 0.45)

                    t_rel = tick_start - catch_start_ts
                    pattern_hint = None
                    # Skip initial 60ms UI spawn animation before logging/pattern matching
                    if t_rel >= 0.06:
                        t_pat = t_rel - 0.06
                        recorded_samples.append((t_pat, norm_fish_y))
                        self.predictor.observe(t_pat, norm_fish_y)
                        pattern_hint = self.predictor.predict_horizon(
                            t_pat, horizon_sec=self.profile.horizon_sec
                        )

                    should_hold = self.controller.update(
                        norm_bar_y,
                        norm_fish_y,
                        tick_start,
                        pattern_hint=pattern_hint,
                        bar_height=bar_h_norm,
                    )
                    self.mouse.set_hold(should_hold)
                else:
                    if reading.fish_y is None:
                        miss_fish_frames += 1
                    if reading.bar_center is None:
                        miss_bar_frames += 1
                    missing_for = tick_start - last_valid_ts
                    if missing_for >= self.profile.miss_release_sec:
                        self.mouse.force_release()
                    bar_still_visible = (
                        reading.bar_center is not None
                        and reading.bar_height is not None
                        and fh > 0
                        and reading.bar_height >= 0.06 * fh
                    )
                    if bar_still_visible:
                        last_bar_ts = tick_start
                    effective_exit_sec = (
                        max(self.profile.miss_exit_sec, 0.85)
                        if (tick_start - last_bar_ts) <= 0.12
                        else self.profile.miss_exit_sec
                    )
                    if missing_for >= effective_exit_sec:
                        # Before assuming the fight ended, check full screen once in case meter shifted
                        if last_seen_bar and not full_rescan_used:
                            full_rescan_used = True
                            full_frame, f_bgr = self.grabber.grab_frame(norm_roi=None)
                            if full_frame is not None:
                                redetected = auto_detect_meter_in_frame(full_frame, self.profile, is_bgr=f_bgr)
                                if redetected is not None:
                                    roi_norm = redetected
                                    self.profile.meter_roi_norm = redetected
                                    last_valid_ts = time.perf_counter()
                                    last_bar_ts = last_valid_ts
                                    logger.info(f"Re-locked fishing meter mid-fight at {redetected}; continuing...")
                                    continue

                        if miss_fish_frames > 0 and miss_bar_frames == 0:
                            exit_reason = "fish_lost_bar_visible"
                        elif miss_bar_frames > 0 and miss_fish_frames == 0:
                            exit_reason = "bar_lost_fish_visible"
                        else:
                            exit_reason = "meter_closed"
                        break

                elapsed = time.perf_counter() - tick_start
                remain = self.profile.target_loop_dt - elapsed
                if remain > 0:
                    time.sleep(remain)
        finally:
            self.mouse.force_release()

        if last_seen_bar and active_frames > 0:
            active_dur = max(0.05, last_valid_ts - catch_start_ts)
            fps = active_frames / active_dur
            overlap_pct = (on_target_frames / active_frames) * 100.0
            self.last_catch_hz = fps
            self.last_catch_overlap_pct = overlap_pct

            matched_id = self.predictor.locked_pattern.pattern_id if self.predictor.locked_pattern else None
            clicks_per_sec = (self.controller.toggle_count / 2.0) / active_dur
            self._pending_catch = {
                "samples": recorded_samples,
                "overlap_pct": overlap_pct,
                "capture_hz": fps,
                "matched_pattern_id": matched_id,
                "active_dur": active_dur,
                "clicks_per_sec": clicks_per_sec,
            }
            logger.info(
                f"Reel finished ({exit_reason}): {active_dur:.2f}s @ {fps:.0f} Hz | "
                f"{overlap_pct:.0f}% overlap | {clicks_per_sec:.1f} clicks/s | "
                f"prelim_pattern={matched_id or 'new'}"
            )
            return True

        return False

    def _finalize_pending_catch(
        self,
        fish_name: Optional[str] = None,
        weight_kg: Optional[float] = None,
        confirmed_caught: Optional[bool] = None,
    ) -> Optional[FishPattern]:
        """Classify and persist the stashed trajectory trace once post-catch OCR completes."""
        pending = self._pending_catch
        self._pending_catch = None
        if not pending:
            return None

        overlap_pct = float(pending["overlap_pct"])
        if confirmed_caught is True:
            outcome = "caught"
        else:
            outcome = "caught" if overlap_pct >= 55.0 else "escaped"

        matched_id = pending["matched_pattern_id"]
        learned = self.pattern_library.record_session(
            pending["samples"],
            overlap_pct=overlap_pct,
            capture_hz=float(pending["capture_hz"]),
            outcome=outcome,
            matched_pattern_id=matched_id,
            fish_name=fish_name,
            weight_kg=weight_kg,
        )
        pat_label = matched_id or (learned.pattern_id if learned else "none")
        species_label = fish_name or (learned.fish_name if learned and learned.fish_name else None)
        species_tag = species_label or "unclassified"
        weight_tag = f" ({weight_kg:.2f} kg)" if weight_kg is not None else ""
        logger.info(
            f"Recorded pattern '{pat_label}' -> species='{species_tag}'{weight_tag} "
            f"[{outcome}, {overlap_pct:.0f}% overlap]"
        )
        return learned

    def _is_cast_visible_in_frame(self, frame: Any, is_bgr: bool) -> bool:
        """Check whether the Cast button is visible (calibrated ROI or lower HUD scan)."""
        if self.profile.button_roi_norm is not None:
            bx0, by0, bw, bh = self.profile.button_roi_norm
            fh, fw = frame.shape[:2]
            btn_crop = frame[
                max(0, int(by0 * fh)) : min(fh, int((by0 + bh) * fh)),
                max(0, int(bx0 * fw)) : min(fw, int((bx0 + bw) * fw)),
            ]
            if btn_crop.size > 0 and has_color_in_frame(
                btn_crop,
                self.profile.cast_rgb,
                tolerance=self.profile.cast_tol,
                min_pixels=12,
                is_bgr=is_bgr,
            ) is not None:
                return True
        return auto_detect_cast_button_in_frame(frame, self.profile, is_bgr=is_bgr) is not None

    def _check_green_continue_in_frame(self, frame: Any, is_bgr: bool) -> Optional[Tuple[int, int]]:
        fh, fw = frame.shape[:2]
        lower_crop = frame[int(0.55 * fh) : int(0.95 * fh), int(0.25 * fw) : int(0.75 * fw)]
        green_pos = has_color_in_frame(
            lower_crop,
            self.profile.continue_green_rgb,
            tolerance=self.profile.continue_green_tol,
            min_pixels=40,
            is_bgr=is_bgr,
        )
        if green_pos is None:
            return None
        click_nx = 0.25 + green_pos[0] * 0.50
        click_ny = 0.55 + green_pos[1] * 0.40
        return self.coord_mapper.norm_to_screen(click_nx, click_ny)

    def _click_until_cast_visible(self, click_pos: Tuple[int, int], max_clicks: int = 4) -> bool:
        """
        Click the catch screen to return to fishing and confirm the Cast button reappears
        (retrying if an animation lock or secondary popup swallowed the first click).
        """
        for attempt in range(max_clicks):
            if not self._is_running:
                return False
            while self._is_paused and self._is_running:
                time.sleep(0.15)

            self.mouse.click(click_pos, hold_sec=0.05)

            # Poll briefly after clicking until Cast returns (or a Continue dialog needs clicking)
            settle_deadline = time.perf_counter() + 0.55
            while self._is_running and time.perf_counter() < settle_deadline:
                time.sleep(0.14)
                self.sync_window()
                cur_frame, cur_bgr = self.grabber.grab_frame(norm_roi=None)
                if cur_frame is None:
                    continue
                if self._is_cast_visible_in_frame(cur_frame, cur_bgr):
                    logger.info("Cast screen confirmed visible after dismissing catch card.")
                    return True
                green_pos = self._check_green_continue_in_frame(cur_frame, cur_bgr)
                if green_pos is not None:
                    logger.info("Secondary Continue modal detected -> clicking Continue...")
                    self.mouse.click(green_pos, hold_sec=0.05)
                    time.sleep(0.30)
                    break

            if attempt + 1 < max_clicks:
                logger.info("Cast button not visible yet after click -> retrying screen click...")

        return False

    def _dismiss_post_catch(self) -> Tuple[Optional[str], Optional[float], bool]:
        """
        OCR the post-catch reward screen to extract fish species & weight,
        then click safely on the screen until the Cast button screen returns.

        Returns (fish_name, weight_kg, saw_catch_card).
        """
        self._resumed_active_meter = False
        time.sleep(0.45)
        start_ts = time.perf_counter()
        deadline = start_ts + 2.30

        best_name: Optional[str] = None
        best_weight: Optional[float] = None
        saw_card = False
        card_retries = 0
        cast_seen = False
        cast_streak = 0

        while self._is_running and time.perf_counter() < deadline:
            if self._is_paused:
                time.sleep(0.15)
                deadline += 0.15
                continue

            self.sync_window()
            frame, is_bgr = self.grabber.grab_frame(norm_roi=None)
            if frame is None:
                time.sleep(0.12)
                continue

            fish_name, weight_kg, is_card = read_catch_card_in_frame(
                frame,
                is_bgr=is_bgr,
                tesseract_cmd=self._tesseract_cmd,
            )
            if fish_name:
                best_name = fish_name
            if weight_kg is not None:
                best_weight = weight_kg
            if is_card:
                saw_card = True

            if best_name or (saw_card and best_weight is not None):
                if not best_name and card_retries < 2:
                    card_retries += 1
                    time.sleep(0.14)
                    continue

                click_pos = self.coord_mapper.norm_to_screen(0.50, 0.32)
                weight_str = f"{best_weight:.2f} kg" if best_weight is not None else "? kg"
                logger.info(
                    f"Catch card classified: species='{best_name or 'unknown'}' | "
                    f"weight={weight_str} -> Clicking to return to fishing..."
                )
                self._click_until_cast_visible(click_pos)
                return (best_name, best_weight, True)

            # Immediately resume reeling if an active tall catch bar is genuinely on screen
            mx0, my0, mw, mh = self._active_meter_roi()
            fh_full, fw_full = frame.shape[:2]
            m_crop = frame[
                max(0, int(my0 * fh_full)) : min(fh_full, int((my0 + mh) * fh_full)),
                max(0, int(mx0 * fw_full)) : min(fw_full, int((mx0 + mw) * fw_full)),
            ]
            if m_crop.size > 0:
                mr = extract_meter_reading(m_crop, self.profile, typical_bar_h=self.typical_bar_h, is_bgr=is_bgr)
                if (
                    mr.fish_y is not None
                    and mr.bar_center is not None
                    and mr.bar_height is not None
                    and mr.frame_height > 0
                    and mr.bar_height >= 0.08 * mr.frame_height
                ):
                    self._resumed_active_meter = True
                    return (best_name, best_weight, saw_card)

            # Check Cast return after fade-in grace period
            if not saw_card and (time.perf_counter() - start_ts) >= 0.65:
                if self._is_cast_visible_in_frame(frame, is_bgr):
                    cast_seen = True
                    cast_streak += 1
                    if cast_streak >= 2:
                        return (None, None, False)
                else:
                    cast_streak = 0

            # Also check for a green Continue/OK dialog button (level-up / milestone modal)
            green_pos = self._check_green_continue_in_frame(frame, is_bgr)
            if green_pos is not None:
                logger.info("Dismissing modal via Continue/OK button...")
                self._click_until_cast_visible(green_pos, max_clicks=2)
                return (best_name, best_weight, saw_card)

            time.sleep(0.14)

        if self._is_running and not self._is_paused and (saw_card or not cast_seen):
            if saw_card:
                click_pos = self.coord_mapper.norm_to_screen(0.50, 0.32)
                logger.info("Post-catch card not OCR-resolved before timeout -> clicking to return to fishing.")
            else:
                bx, by = (
                    self.profile.button_pos_norm
                    if self.profile.button_pos_norm is not None
                    else aspect_button_fallback_norm(self.coord_mapper.width, self.coord_mapper.height)
                )
                click_pos = self.coord_mapper.norm_to_screen(bx, by)
                logger.info("Post-catch state unclear after timeout -> clicking safe button spot to resume.")
            self._click_until_cast_visible(click_pos, max_clicks=2)

        return (best_name, best_weight, saw_card)

    def run_interactive_calibration(self) -> None:
        """Guided CLI calibration to save custom normalized meter + button ROIs."""
        import pyautogui
        import keyboard

        self.window_mgr.find_window()
        self.sync_window()
        print("\n=== Interactive Fishing Calibration ===")
        print(
            f"Detected BTD6 client rect: {self.coord_mapper.left}, {self.coord_mapper.top}, "
            f"{self.coord_mapper.width}x{self.coord_mapper.height}"
        )
        print("1. Open a fishing spot in BTD6 so the Cast button / fishing meter is visible.")
        print("2. Hover mouse at the TOP-LEFT corner of the vertical fishing meter and press SPACE.")
        keyboard.wait("space")
        x1, y1 = pyautogui.position()
        nx1, ny1 = self.coord_mapper.screen_to_norm(x1, y1)
        time.sleep(0.3)

        print("3. Hover mouse at the BOTTOM-RIGHT corner of the vertical fishing meter and press SPACE.")
        keyboard.wait("space")
        x2, y2 = pyautogui.position()
        nx2, ny2 = self.coord_mapper.screen_to_norm(x2, y2)
        time.sleep(0.3)

        print("4. Hover mouse over the center of the orange CAST button and press SPACE.")
        keyboard.wait("space")
        bx, by = pyautogui.position()
        bnx, bny = self.coord_mapper.screen_to_norm(bx, by)

        rx = min(nx1, nx2)
        ry = min(ny1, ny2)
        rw = max(0.02, abs(nx2 - nx1))
        rh = max(0.15, abs(ny2 - ny1))

        self.profile.meter_roi_norm = (round(rx, 4), round(ry, 4), round(rw, 4), round(rh, 4))
        self.profile.button_pos_norm = (round(bnx, 4), round(bny, 4))
        self.profile.button_roi_norm = (
            round(_clamp(bnx - 0.03, 0.0, 0.94), 4),
            round(_clamp(bny - 0.025, 0.0, 0.95), 4),
            0.06,
            0.05,
        )
        self.profile.save_json(self.calibration_path)
        print(f"\nSaved fishing calibration to '{self.calibration_path}'.")

    def print_patterns_summary(self) -> None:
        """Display learned fish pattern statistics cleanly to stdout."""
        pats = self.pattern_library.patterns
        print(f"\n=== Learned Fish Patterns ({len(pats)}) ===")
        if not pats:
            print("No fish patterns learned yet. Fish a few catches with --mode fishing to log patterns.")
            return
        for p in pats:
            species = p.fish_name or "-"
            if p.min_weight_kg is not None and p.max_weight_kg is not None:
                if abs(p.max_weight_kg - p.min_weight_kg) < 0.005:
                    wt_info = f"{p.min_weight_kg:.2f} kg"
                else:
                    wt_info = f"{p.min_weight_kg:.2f}..{p.max_weight_kg:.2f} kg"
            elif p.min_weight_kg is not None:
                wt_info = f"{p.min_weight_kg:.2f} kg"
            else:
                wt_info = "-"
            loop_info = f"loop T={p.period_sec:.2f}s" if p.is_periodic and p.period_sec else f"trace {len(p.values)*p.dt:.1f}s"
            print(
                f"  {p.pattern_id:10s} | {species:18s} | {wt_info:13s} | {loop_info:14s} "
                f"| span {p.min_y:.2f}..{p.max_y:.2f} | seen={p.seen_count:2d} "
                f"caught={p.caught_count:2d} avg_overlap={p.avg_overlap_pct:.0f}%"
            )

    def run(self) -> None:
        """Main fishing automation loop."""
        logger.info("Starting AutoBTD6 Fishing Bot...")
        logger.info(f"Loaded {len(self.pattern_library.patterns)} learned fish pattern(s) for horizon prediction.")
        self._is_running = True
        self.hotkeys.start()

        if self.window_mgr.find_window():
            logger.info("BloonsTD6 window located! Focusing...")
            self.window_mgr.focus()
            time.sleep(0.35)
        else:
            logger.warning("BloonsTD6 window not found; using full display dimensions.")

        self.sync_window()
        logger.info(
            f"Client area: {self.coord_mapper.width}x{self.coord_mapper.height} "
            f"@ ({self.coord_mapper.left}, {self.coord_mapper.top})"
        )

        last_full_scan_ts = 0.0
        no_action_since = time.perf_counter()
        last_idle_log_ts = 0.0

        try:
            while self._is_running:
                if self._is_paused:
                    self.mouse.force_release()
                    time.sleep(0.2)
                    no_action_since = time.perf_counter()
                    continue

                self.sync_window()

                # 1. Fast check on active meter lane
                meter_roi = self._active_meter_roi()
                m_frame, m_bgr = self.grabber.grab_frame(norm_roi=meter_roi)
                if m_frame is not None:
                    reading = extract_meter_reading(m_frame, self.profile, is_bgr=m_bgr)
                    if reading.fish_y is not None and reading.bar_center is not None:
                        self.state = FishingState.REELING
                        logger.info("Active fishing meter detected! Reeling in fish...")
                        if self.catch_fish():
                            self.state = FishingState.POST_CATCH
                            fish_name, weight_kg, confirmed = self._dismiss_post_catch()
                            if self._resumed_active_meter:
                                logger.info("Fishing meter still active -> resuming catch instead of completing.")
                                self._pending_catch = None
                            else:
                                self.fish_caught += 1
                                logger.info(f"Completed catch attempt #{self.fish_caught}.")
                                self._finalize_pending_catch(
                                    fish_name=fish_name,
                                    weight_kg=weight_kg,
                                    confirmed_caught=confirmed,
                                )
                        no_action_since = time.perf_counter()
                        continue

                # Throttled full-frame discovery when idle (never runs in hot catch/wait loops)
                now = time.perf_counter()
                if self.profile.meter_roi_norm is None and (now - last_full_scan_ts) >= 0.40:
                    last_full_scan_ts = now
                    if self._calibrate_meter_from_full_frame():
                        no_action_since = now
                        continue

                # 2. Check for Cast button
                cast_ready_pos: Optional[Tuple[int, int]] = None
                if self.profile.button_pos_norm is not None:
                    btn_frame, btn_bgr = self.grabber.grab_frame(norm_roi=self._active_button_roi())
                    if btn_frame is not None and has_color_in_frame(
                        btn_frame,
                        self.profile.cast_rgb,
                        tolerance=self.profile.cast_tol,
                        min_pixels=12,
                        is_bgr=btn_bgr,
                    ):
                        cast_ready_pos = self.coord_mapper.norm_to_screen(*self.profile.button_pos_norm)
                else:
                    if self._calibrate_button_from_full_frame() and self.profile.button_pos_norm is not None:
                        cast_ready_pos = self.coord_mapper.norm_to_screen(*self.profile.button_pos_norm)

                if cast_ready_pos is not None:
                    no_action_since = time.perf_counter()
                    self.state = FishingState.CAST_READY
                    logger.info("Cast button detected -> Casting line...")
                    self.mouse.click(cast_ready_pos, hold_sec=0.05)
                    time.sleep(self.profile.cast_cooldown_sec)

                    # 3. High-speed WAIT_BITE poll (uses slim meter + button ROIs -> <10ms reaction!)
                    self.state = FishingState.WAIT_BITE
                    bite_deadline = time.perf_counter() + self.profile.bite_timeout_sec
                    logger.info("Waiting for bite...")
                    poll_count = 0
                    bite_or_recast = False
                    while self._is_running and time.perf_counter() < bite_deadline:
                        if self._is_paused:
                            time.sleep(0.12)
                            continue

                        t_poll = time.perf_counter()
                        poll_count += 1
                        m_frame, m_bgr = self.grabber.grab_frame(norm_roi=self._active_meter_roi())
                        if m_frame is not None:
                            r = extract_meter_reading(m_frame, self.profile, is_bgr=m_bgr)
                            if r.fish_y is not None and r.bar_center is not None:
                                bite_or_recast = True
                                break

                        # Periodic off-column meter discovery fallback only if not yet locked
                        if self.profile.meter_roi_norm is None and (poll_count % 15 == 0):
                            if self._calibrate_meter_from_full_frame():
                                bite_or_recast = True
                                break

                        b_frame, b_bgr = self.grabber.grab_frame(norm_roi=self._active_button_roi())
                        if b_frame is not None and has_color_in_frame(
                            b_frame,
                            self.profile.cast_rgb,
                            tolerance=self.profile.cast_tol,
                            min_pixels=15,
                            is_bgr=b_bgr,
                        ):
                            bite_or_recast = True
                            break

                        poll_elapsed = time.perf_counter() - t_poll
                        if poll_elapsed < self.profile.wait_bite_poll_dt:
                            time.sleep(self.profile.wait_bite_poll_dt - poll_elapsed)

                    if not bite_or_recast and not self._has_saved_calibration:
                        logger.info("Bite wait timed out without meter/Cast lock; resetting auto-calibration.")
                        self.profile.button_pos_norm = None
                        self.profile.button_roi_norm = None
                        self.profile.meter_roi_norm = None
                    no_action_since = time.perf_counter()
                    continue

                idle_sec = now - no_action_since
                if (
                    idle_sec >= 4.0
                    and not self._has_saved_calibration
                    and (self.profile.button_pos_norm is not None or self.profile.meter_roi_norm is not None)
                ):
                    logger.info("No Cast/Meter seen for 4s; resetting auto-calibration and re-scanning...")
                    self.profile.button_pos_norm = None
                    self.profile.button_roi_norm = None
                    self.profile.meter_roi_norm = None
                    no_action_since = now
                elif (now - last_idle_log_ts) >= 8.0 and idle_sec >= 2.0:
                    last_idle_log_ts = now
                    logger.info(
                        f"Scanning for Cast button or active fishing meter... "
                        f"({self.coord_mapper.width}x{self.coord_mapper.height})"
                    )

                time.sleep(0.10)

        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received.")
        finally:
            if self._pending_catch is not None:
                self._finalize_pending_catch()
            self.mouse.force_release()
            self.grabber.close()
            self.hotkeys.stop()
            logger.info("Fishing Bot shut down cleanly.")


def main() -> None:
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(description="AutoBTD6 - Legends Fishing Minigame Automation")
    parser.add_argument("--calibrate", action="store_true", help="Interactively calibrate meter and button regions")
    parser.add_argument("--patterns", action="store_true", help="Show learned fish patterns and exit")
    args = parser.parse_args()

    bot = FishingBot()
    if args.patterns:
        bot.print_patterns_summary()
        return
    if args.calibrate:
        bot.run_interactive_calibration()
        return

    print("======================================================")
    print("           AutoBTD6 Fishing Bot Starting...           ")
    print(f"  Patterns: {len(bot.pattern_library.patterns)} learned in {bot.profile.patterns_dir}/")
    print("  Controls: F9 = Pause/Resume | F12 = Emergency Stop")
    print("======================================================")
    bot.run()


if __name__ == "__main__":
    main()
