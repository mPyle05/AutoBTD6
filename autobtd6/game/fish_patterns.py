"""
Fish Movement Pattern Logger, Library, and Online Horizon Predictor for AutoBTD6.

Every fish in Bloons TD 6 Legends follows deterministic movement loops (with optional
phase offsets and weight/shiny speed multipliers). This module:
1. Logs normalized catch trajectories to disk (`fish_patterns/logs/`).
2. Extracts loop periods and stores deduplicated canonical patterns (`fish_patterns/library.json`).
3. Matches live fish trajectories in real time (<0.5ms) against saved patterns OR
   self-repeating loops within the current fight, supplying future horizon lookahead
   so the catch bar anticipates sharp turns before they happen.
"""

from __future__ import annotations

import os
import json
import math
import time
import glob
import logging
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Optional, Sequence, Tuple, Dict, Any

logger = logging.getLogger("AutoBTD6.FishPatterns")

DEFAULT_PATTERNS_DIR = "fish_patterns"
CANONICAL_DT = 0.02  # 50 Hz fixed grid for fast cross-session matching


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def resample_trace(samples: Sequence[Tuple[float, float]], dt_grid: float = CANONICAL_DT) -> List[float]:
    """
    Linearly resample irregular (t_rel, y) samples onto a uniform dt_grid timeline,
    then apply a gentle 3-tap symmetric smoothing filter to remove 1px staircase jitter.
    """
    if not samples:
        return []
    if len(samples) == 1:
        return [round(float(samples[0][1]), 5)]

    ordered = sorted(samples, key=lambda p: p[0])
    t0 = ordered[0][0]
    norm_samples = [(t - t0, float(y)) for t, y in ordered]
    total_dur = norm_samples[-1][0]
    n_out = max(1, int(math.floor(total_dur / dt_grid)) + 1)

    grid: List[float] = []
    idx = 0
    n_in = len(norm_samples)

    for k in range(n_out):
        tk = k * dt_grid
        while idx + 1 < n_in and norm_samples[idx + 1][0] < tk:
            idx += 1
        if idx + 1 >= n_in:
            y = norm_samples[-1][1]
        else:
            ta, ya = norm_samples[idx]
            tb, yb = norm_samples[idx + 1]
            span = tb - ta
            if span <= 1e-9:
                y = yb
            else:
                frac = _clamp((tk - ta) / span, 0.0, 1.0)
                y = ya + frac * (yb - ya)
        grid.append(y)

    if len(grid) < 3:
        return [round(v, 5) for v in grid]

    # Symmetric [0.25, 0.5, 0.25] smoothing preserves endpoints & phase cleanly
    smoothed = [grid[0]]
    for i in range(1, len(grid) - 1):
        smoothed.append(0.25 * grid[i - 1] + 0.50 * grid[i] + 0.25 * grid[i + 1])
    smoothed.append(grid[-1])
    return [round(v, 5) for v in smoothed]


def _series_std(series: Sequence[float]) -> float:
    n = len(series)
    if n < 2:
        return 0.0
    mean = sum(series) / n
    var = sum((x - mean) ** 2 for x in series) / n
    return math.sqrt(var)


def detect_loop_period(
    series: Sequence[float],
    dt_grid: float = CANONICAL_DT,
    min_period_sec: float = 1.2,
    max_period_sec: float = 12.0,
) -> Optional[Tuple[float, float]]:
    """
    Detect the fundamental repeating loop period T (in seconds) of a resampled fish trace.
    Selects the shortest strong autocorrelation minimum to avoid subharmonic doubling (2*T).
    Returns (period_sec, loop_rmse) or None if non-periodic / stationary.
    """
    n = len(series)
    min_lag = max(10, int(round(min_period_sec / dt_grid)))
    max_lag = min(int(round(max_period_sec / dt_grid)), int(n * 0.65))
    if n < min_lag + 20 or max_lag <= min_lag:
        return None

    ptp = max(series) - min(series)
    std = _series_std(series)
    if ptp < 0.07 or std < 0.025:
        return None

    best_rmse_per_lag: List[Tuple[int, float]] = []
    # Compute lag MSE across overlap window
    for lag in range(min_lag, max_lag + 1):
        count = n - lag
        if count < max(20, min_lag // 2):
            break
        err_sq = 0.0
        for i in range(count):
            d = series[i] - series[i + lag]
            err_sq += d * d
        rmse = math.sqrt(err_sq / count)
        best_rmse_per_lag.append((lag, rmse))

    if not best_rmse_per_lag:
        return None

    global_min_lag, global_min_rmse = min(best_rmse_per_lag, key=lambda x: x[1])
    rmse_limit = min(0.050, 0.34 * std)
    if global_min_rmse > rmse_limit:
        return None

    # Pick the FIRST local minimum within tolerance of the global minimum so we get T, not 2*T
    threshold = max(global_min_rmse * 1.45, global_min_rmse + 0.008)
    for idx in range(1, len(best_rmse_per_lag) - 1):
        lag, r_mid = best_rmse_per_lag[idx]
        r_prev = best_rmse_per_lag[idx - 1][1]
        r_next = best_rmse_per_lag[idx + 1][1]
        if r_mid <= r_prev and r_mid <= r_next and r_mid <= threshold and r_mid <= rmse_limit:
            return round(lag * dt_grid, 3), round(r_mid, 5)

    return round(global_min_lag * dt_grid, 3), round(global_min_rmse, 5)


def _eval_array_interpolated(values: Sequence[float], idx_f: float, wrap: bool) -> float:
    n = len(values)
    if n == 0:
        return 0.5
    if n == 1:
        return values[0]

    if wrap:
        idx_f = idx_f % n
        i0 = int(math.floor(idx_f)) % n
        i1 = (i0 + 1) % n
        frac = idx_f - math.floor(idx_f)
    else:
        if idx_f <= 0.0:
            return values[0]
        if idx_f >= n - 1:
            return values[-1]
        i0 = int(math.floor(idx_f))
        i1 = min(n - 1, i0 + 1)
        frac = idx_f - i0

    return values[i0] + frac * (values[i1] - values[i0])


@dataclass
class FishPattern:
    """Canonical representation of one learned fish movement pattern."""

    pattern_id: str
    fish_name: Optional[str] = None
    dt: float = CANONICAL_DT
    is_periodic: bool = False
    period_sec: Optional[float] = None
    values: List[float] = field(default_factory=list)
    prefix_values: List[float] = field(default_factory=list)
    start_y: float = 0.5
    min_y: float = 0.0
    max_y: float = 1.0
    min_weight_kg: Optional[float] = None
    max_weight_kg: Optional[float] = None
    seen_count: int = 1
    caught_count: int = 0
    avg_overlap_pct: float = 0.0
    last_seen: str = ""

    def eval_at(self, time_sec: float, speed_scale: float = 1.0, phase_offset_sec: float = 0.0) -> float:
        """Evaluate normalized fish Y at given time, supporting wrap-around loops & speed scaling."""
        t_eff = (time_sec * speed_scale) + phase_offset_sec
        if self.is_periodic and self.values:
            return _eval_array_interpolated(self.values, t_eff / self.dt, wrap=True)
        src = self.values if self.values else self.prefix_values
        return _eval_array_interpolated(src, t_eff / self.dt, wrap=False)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FishPattern":
        return cls(
            pattern_id=str(data.get("pattern_id", "pattern_000")),
            fish_name=data.get("fish_name"),
            dt=float(data.get("dt", CANONICAL_DT)),
            is_periodic=bool(data.get("is_periodic", False)),
            period_sec=data.get("period_sec"),
            values=[float(v) for v in data.get("values", [])],
            prefix_values=[float(v) for v in data.get("prefix_values", [])],
            start_y=float(data.get("start_y", 0.5)),
            min_y=float(data.get("min_y", 0.0)),
            max_y=float(data.get("max_y", 1.0)),
            min_weight_kg=data.get("min_weight_kg"),
            max_weight_kg=data.get("max_weight_kg"),
            seen_count=int(data.get("seen_count", 1)),
            caught_count=int(data.get("caught_count", 0)),
            avg_overlap_pct=float(data.get("avg_overlap_pct", 0.0)),
            last_seen=str(data.get("last_seen", "")),
        )


def _normalize_species_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    cleaned = "".join(ch if (ch.isalnum() or ch in (" ", "-", "'")) else " " for ch in name.upper()).strip()
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) >= 3 else None


def _species_match(a: Optional[str], b: Optional[str]) -> bool:
    """Case-insensitive species comparison with 1-char OCR typo tolerance for long names."""
    na = _normalize_species_name(a)
    nb = _normalize_species_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    from difflib import SequenceMatcher
    return SequenceMatcher(None, na, nb).ratio() >= 0.84


def _match_series_against_pattern(
    live_grid: Sequence[float],
    pattern: FishPattern,
    speed_scales: Sequence[float] = (0.76, 0.82, 0.88, 0.94, 1.0, 1.06, 1.12, 1.20, 1.28),
    dt: float = CANONICAL_DT,
    is_start_aligned: bool = True,
) -> Tuple[float, float, float]:
    """
    Find best (speed_scale, phase_offset_sec, rmse) matching live_grid against pattern.
    Adds a tiny preference toward scale=1.0 on flat ties so low-variance windows do not
    lock onto distorted speed ratios.
    """
    m = len(live_grid)
    if m < 15:
        return (1.0, 0.0, 999.0)

    best_score = 999.0
    best_rmse = 999.0
    best_scale = 1.0
    best_phase = 0.0

    # 1. Start-aligned prefix check (skip potential first 2 samples if t=0 UI animation spiked)
    if is_start_aligned and len(pattern.prefix_values) >= 25:
        pvals = pattern.prefix_values
        p_len = len(pvals)
        t_live_max = (m - 1) * dt
        for s in speed_scales:
            if t_live_max * s <= (p_len - 1) * dt + 0.06:
                for shift in (-2, -1, 0, 1, 2, 3):
                    phase_sec = shift * dt
                    sq = 0.0
                    valid_k = 0
                    for k in range(m):
                        idx_f = ((k * dt * s) + phase_sec) / dt
                        if 0.0 <= idx_f <= p_len - 1:
                            pred = _eval_array_interpolated(pvals, idx_f, wrap=False)
                            d = live_grid[k] - pred
                            sq += d * d
                            valid_k += 1
                    if valid_k >= max(15, int(0.8 * m)):
                        rmse = math.sqrt(sq / valid_k)
                        score = rmse + 0.0025 * abs(s - 1.0)
                        if score < best_score:
                            best_score = score
                            best_rmse = rmse
                            best_scale = s
                            best_phase = phase_sec

    # 2. Periodic tail sliding phase match (handles any start phase & mid-fight sync)
    if pattern.is_periodic and len(pattern.values) >= 15:
        loop = pattern.values
        n_loop = len(loop)
        tail_len = min(m, 75)
        tail = live_grid[-tail_len:]
        tail_start_t = (m - tail_len) * dt

        step_coarse = max(1, n_loop // 28)
        for s in speed_scales:
            best_coarse_phase_idx = 0
            best_coarse_sq = 1e9
            for p_idx in range(0, n_loop, step_coarse):
                sq = 0.0
                for j in range(0, tail_len, 2):
                    t_rel = j * dt * s
                    pred = _eval_array_interpolated(loop, p_idx + (t_rel / dt), wrap=True)
                    d = tail[j] - pred
                    sq += d * d
                if sq < best_coarse_sq:
                    best_coarse_sq = sq
                    best_coarse_phase_idx = p_idx

            for dp in range(-step_coarse, step_coarse + 1):
                p_idx = (best_coarse_phase_idx + dp) % n_loop
                sq = 0.0
                for j in range(tail_len):
                    t_rel = j * dt * s
                    pred = _eval_array_interpolated(loop, p_idx + (t_rel / dt), wrap=True)
                    d = tail[j] - pred
                    sq += d * d
                rmse = math.sqrt(sq / tail_len)
                score = rmse + 0.0025 * abs(s - 1.0)
                if score < best_score:
                    best_score = score
                    best_rmse = rmse
                    best_scale = s
                    best_phase = (p_idx * dt) - (tail_start_t * s)

    return best_scale, best_phase, best_rmse


class PatternLibrary:
    """
    Persistent repository of logged catch sessions and learned canonical fish patterns.
    """

    def __init__(self, base_dir: str = DEFAULT_PATTERNS_DIR, max_raw_logs: int = 200):
        self.base_dir = base_dir
        self.library_path = os.path.join(base_dir, "library.json")
        self.logs_dir = os.path.join(base_dir, "logs")
        self.max_raw_logs = max_raw_logs
        self.patterns: List[FishPattern] = []
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.library_path):
            self.patterns = []
            return
        try:
            with open(self.library_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.patterns = [FishPattern.from_dict(p) for p in data.get("patterns", [])]
            logger.info(f"Loaded {len(self.patterns)} learned fish pattern(s) from '{self.library_path}'.")
        except Exception as e:
            logger.warning(f"Failed to load fish pattern library '{self.library_path}': {e}")
            self.patterns = []

    def save(self) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "patterns": [p.to_dict() for p in self.patterns],
        }
        with open(self.library_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

    def _save_raw_log(self, log_payload: Dict[str, Any]) -> str:
        os.makedirs(self.logs_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = os.path.join(self.logs_dir, f"catch_{stamp}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(log_payload, f, indent=2)

        # Prune oldest raw session files cleanly if over limit
        logs = sorted(glob.glob(os.path.join(self.logs_dir, "catch_*.json")))
        while len(logs) > self.max_raw_logs:
            oldest = logs.pop(0)
            try:
                os.remove(oldest)
            except OSError:
                pass
        return path

    def record_session(
        self,
        samples: Sequence[Tuple[float, float]],
        overlap_pct: float = 0.0,
        capture_hz: float = 0.0,
        outcome: str = "unknown",
        matched_pattern_id: Optional[str] = None,
        fish_name: Optional[str] = None,
        weight_kg: Optional[float] = None,
    ) -> Optional[FishPattern]:
        """
        Log a completed catch session, detect repeating period if any,
        and learn/classify canonical patterns (including OCR species labels).
        """
        if len(samples) < 15:
            return None

        norm_name = _normalize_species_name(fish_name)
        t_start = samples[0][0]
        duration = samples[-1][0] - t_start
        series = resample_trace(samples, dt_grid=CANONICAL_DT)
        if len(series) < 25:
            return None

        period_info = detect_loop_period(series, dt_grid=CANONICAL_DT)
        loop_offset = 0
        # If initial bite splash differs from later steady periodic loop, retry skipping first 0.5s
        if period_info is None and len(series) > 85:
            period_info = detect_loop_period(series[25:], dt_grid=CANONICAL_DT)
            if period_info is not None:
                loop_offset = 25

        is_periodic = period_info is not None
        period_sec = period_info[0] if period_info else None
        loop_rmse = period_info[1] if period_info else None

        now_iso = datetime.now().isoformat(timespec="seconds")
        log_payload = {
            "timestamp": now_iso,
            "fish_name": norm_name,
            "weight_kg": weight_kg,
            "duration_sec": round(duration, 3),
            "sample_count": len(samples),
            "capture_hz": round(capture_hz, 1),
            "overlap_pct": round(overlap_pct, 1),
            "outcome": outcome,
            "matched_pattern_id": matched_pattern_id,
            "is_periodic": is_periodic,
            "period_sec": period_sec,
            "loop_rmse": loop_rmse,
            "dt_grid": CANONICAL_DT,
            "trace_50hz": series,
        }
        log_path = self._save_raw_log(log_payload)
        logger.debug(f"Saved fishing trajectory log: '{log_path}' ({duration:.2f}s, {len(series)} grid pts)")

        # Require >= 1.8s before storing a canonical template; still label matched pattern if known!
        ptp = max(series) - min(series)
        if duration < 1.8 or (ptp < 0.05 and norm_name is None):
            if norm_name and matched_pattern_id:
                for p in self.patterns:
                    if p.pattern_id == matched_pattern_id and not p.fish_name:
                        p.fish_name = norm_name
                        self.save()
                        return p
            return None

        if is_periodic and period_sec is not None:
            cycle_len = max(10, int(round(period_sec / CANONICAL_DT)))
            body = series[loop_offset:]
            raw_cycle = []
            for i in range(cycle_len):
                vals = [body[j] for j in range(i, len(body), cycle_len)]
                raw_cycle.append(round(sum(vals) / len(vals), 5))
            shift = (-loop_offset) % cycle_len
            canonical_vals = raw_cycle[shift:] + raw_cycle[:shift]
        else:
            canonical_vals = list(series[: min(len(series), 750)])

        prefix_vals = list(series[: min(len(series), 175)])

        best_pat: Optional[FishPattern] = None
        best_rmse = 999.0
        best_scale = 1.0
        best_phase = 0.0

        # 1. If OCR identified the species name, prefer matching patterns with the same species
        if norm_name:
            same_species = [p for p in self.patterns if _species_match(p.fish_name, norm_name)]
            for pat in same_species:
                s, ph, rmse = _match_series_against_pattern(
                    series[: min(len(series), 250)],
                    pat,
                    speed_scales=(0.70, 0.76, 0.82, 0.88, 0.94, 1.0, 1.06, 1.12, 1.20, 1.28, 1.36),
                    dt=CANONICAL_DT,
                    is_start_aligned=True,
                )
                if rmse < best_rmse:
                    best_rmse = rmse
                    best_pat = pat
                    best_scale = s
                    best_phase = ph

        # 2. Otherwise (or if no species pattern matched well), check all patterns to deduplicate/backfill name
        if best_pat is None or best_rmse > 0.065:
            for pat in self.patterns:
                # Never merge two DIFFERENT confirmed species together
                if norm_name and pat.fish_name and not _species_match(pat.fish_name, norm_name):
                    continue
                s, ph, rmse = _match_series_against_pattern(
                    series[: min(len(series), 250)],
                    pat,
                    speed_scales=(0.76, 0.82, 0.88, 0.94, 1.0, 1.06, 1.12, 1.20, 1.28),
                    dt=CANONICAL_DT,
                    is_start_aligned=True,
                )
                if rmse < best_rmse:
                    best_rmse = rmse
                    best_pat = pat
                    best_scale = s
                    best_phase = ph

        merge_thresh = 0.065 if (norm_name and best_pat is not None and _species_match(best_pat.fish_name, norm_name)) else 0.055
        if best_pat is not None and best_rmse <= merge_thresh:
            best_pat.seen_count += 1
            if norm_name and not best_pat.fish_name:
                best_pat.fish_name = norm_name
            if weight_kg is not None:
                best_pat.min_weight_kg = weight_kg if best_pat.min_weight_kg is None else min(best_pat.min_weight_kg, weight_kg)
                best_pat.max_weight_kg = weight_kg if best_pat.max_weight_kg is None else max(best_pat.max_weight_kg, weight_kg)
            if outcome == "caught":
                best_pat.caught_count += 1
            alpha = max(0.15, 1.0 / best_pat.seen_count)
            best_pat.avg_overlap_pct = round(
                (1.0 - alpha) * best_pat.avg_overlap_pct + alpha * overlap_pct, 1
            )
            best_pat.last_seen = now_iso

            if abs(best_scale - 1.0) <= 0.03 and abs(best_phase) <= 0.06 and outcome != "escaped":
                for i in range(min(len(best_pat.prefix_values), len(prefix_vals))):
                    best_pat.prefix_values[i] = round(
                        (1.0 - alpha) * best_pat.prefix_values[i] + alpha * prefix_vals[i], 5
                    )
                if best_pat.is_periodic and len(best_pat.values) > 0 and is_periodic:
                    for i in range(len(best_pat.values)):
                        obs_y = _eval_array_interpolated(canonical_vals, i, wrap=True)
                        best_pat.values[i] = round(
                            (1.0 - alpha) * best_pat.values[i] + alpha * obs_y, 5
                        )

            self.save()
            label = f"{best_pat.pattern_id} ({best_pat.fish_name})" if best_pat.fish_name else best_pat.pattern_id
            logger.info(
                f"Reinforced learned pattern '{label}' "
                f"(seen={best_pat.seen_count}, rmse={best_rmse:.3f}, scale={best_scale:.2f}x)."
            )
            return best_pat

        new_id = f"fish_{len(self.patterns) + 1:03d}"
        new_pat = FishPattern(
            pattern_id=new_id,
            fish_name=norm_name,
            dt=CANONICAL_DT,
            is_periodic=is_periodic,
            period_sec=period_sec,
            values=canonical_vals,
            prefix_values=prefix_vals,
            start_y=round(series[0], 4),
            min_y=round(min(series), 4),
            max_y=round(max(series), 4),
            min_weight_kg=weight_kg,
            max_weight_kg=weight_kg,
            seen_count=1,
            caught_count=1 if outcome == "caught" else 0,
            avg_overlap_pct=round(overlap_pct, 1),
            last_seen=now_iso,
        )
        self.patterns.append(new_pat)
        self.save()
        label = f"{new_id} ({norm_name})" if norm_name else new_id
        logger.info(
            f"Learned NEW fish pattern '{label}' "
            f"({'loop T=' + str(period_sec) + 's' if is_periodic else 'trace'}, "
            f"range={new_pat.min_y:.2f}..{new_pat.max_y:.2f}). Total patterns: {len(self.patterns)}"
        )
        return new_pat


class OnlinePatternPredictor:
    """
    Real-time fish trajectory matcher and horizon predictor.

    Supports TWO simultaneous prediction modes during an active catch:
    1. Library match: identifies which known FishPattern from `PatternLibrary` is active
       within ~0.4-1.0s (with speed-scale and phase alignment).
    2. Live self-loop match: if a new fish repeats within the current fight (~3.5s+),
       detects the self-loop directly from current history before it is even saved.

    Includes strict residual verification so predictions unlock instantaneously if
    actual fish behavior diverges from the matched template.
    """

    def __init__(
        self,
        library: PatternLibrary,
        dt_grid: float = CANONICAL_DT,
        lock_rmse_threshold: float = 0.032,
        unlock_error_threshold: float = 0.048,
    ):
        self.library = library
        self.dt_grid = dt_grid
        self.lock_rmse_threshold = lock_rmse_threshold
        self.unlock_error_threshold = unlock_error_threshold

        self.reset()

    def reset(self) -> None:
        self.raw_samples: List[Tuple[float, float]] = []
        self.grid_y: List[float] = []
        self._next_grid_t: float = 0.0

        self.locked_pattern: Optional[FishPattern] = None
        self.locked_scale: float = 1.0
        self.locked_phase_sec: float = 0.0
        self.locked_period_sec: Optional[float] = None  # Non-None when live self-loop locked
        self.confidence: float = 0.0
        self._diverge_streak: int = 0
        self._rolling_err: float = 0.0
        self._last_match_check_t: float = -1.0
        self._last_refine_t: float = -1.0
        self._last_live_y: Optional[float] = None

    def observe(self, t_rel: float, fish_y: float) -> None:
        """Record new live fish measurement and maintain 50 Hz uniform grid buffer."""
        self.raw_samples.append((t_rel, fish_y))
        self._last_live_y = fish_y

        # Populate uniform 50 Hz bins incrementally in O(1) amortized
        while self._next_grid_t <= t_rel + 1e-9:
            if len(self.raw_samples) == 1:
                val = fish_y
            else:
                t_prev, y_prev = self.raw_samples[-2]
                span = t_rel - t_prev
                if span <= 1e-9:
                    val = fish_y
                else:
                    frac = _clamp((self._next_grid_t - t_prev) / span, 0.0, 1.0)
                    val = y_prev + frac * (fish_y - y_prev)
            self.grid_y.append(val)
            self._next_grid_t += self.dt_grid

        # Continuous consistency verification & periodic phase/scale refinement when locked
        if self.locked_pattern is not None or self.locked_period_sec is not None:
            if self.locked_pattern is not None and (t_rel - self._last_refine_t) >= 0.24 and len(self.grid_y) >= 45:
                self._last_refine_t = t_rel
                self._refine_locked_pattern()

            expected_now = self._eval_current(t_rel)
            if expected_now is not None:
                err = abs(fish_y - expected_now)
                self._rolling_err = (0.30 * err) + (0.70 * self._rolling_err)
                if err > self.unlock_error_threshold:
                    self._diverge_streak += 1
                else:
                    self._diverge_streak = 0

                if self._diverge_streak >= 3 or self._rolling_err > (self.unlock_error_threshold * 0.80):
                    logger.debug(
                        f"Unlocking pattern prediction due to live divergence (err={err:.3f}, avg={self._rolling_err:.3f})."
                    )
                    self._unlock()

        # Wait until >= 0.84s AND real range ptp >= 0.12 before locking a speed scale
        if (
            self.locked_pattern is None
            and self.locked_period_sec is None
            and len(self.grid_y) >= 42
            and (t_rel - self._last_match_check_t) >= 0.06
        ):
            self._last_match_check_t = t_rel
            self._try_match(t_rel)

    def _refine_locked_pattern(self) -> None:
        """Keep periodic phase & speed scale calibrated cleanly against recent live samples."""
        pat = self.locked_pattern
        if pat is None or not pat.is_periodic or len(pat.values) < 15:
            return
        tail_len = min(len(self.grid_y), 50)
        tail = self.grid_y[-tail_len:]
        tail_start_t = (len(self.grid_y) - tail_len) * self.dt_grid
        candidate_scales = [
            _clamp(self.locked_scale + ds, 0.72, 1.32) for ds in (-0.04, -0.02, 0.0, 0.02, 0.04)
        ]
        s, ph, rmse = _match_series_against_pattern(
            tail,
            pat,
            speed_scales=candidate_scales,
            dt=self.dt_grid,
            is_start_aligned=False,
        )
        # Re-anchor phase relative to t=0 from tail_start_t
        if rmse < max(self.lock_rmse_threshold * 1.15, self._rolling_err):
            # In tail match with is_start_aligned=False, returned ph was tail[0]-relative:
            # eval(t_global) matches tail[j] at t_global = tail_start_t + j*dt
            # => t_global * s + ph_global == j * dt * s + ph_tail
            # => ph_global = ph_tail - tail_start_t * s
            # Wait: _match_series_against_pattern ALREADY did best_phase = (p_idx*dt) - (tail_start_t*s)
            # relative to `tail` passed in (whose len was tail_len)! So relative to `grid_y`:
            self.locked_scale = s
            self.locked_phase_sec = ph - (tail_start_t * s)

    def _unlock(self) -> None:
        self.locked_pattern = None
        self.locked_period_sec = None
        self.confidence = 0.0
        self._diverge_streak = 0
        self._rolling_err = 0.0

    def _try_match(self, t_rel: float) -> None:
        # Require non-trivial movement range so flat starts never lock bogus speed scales
        ptp = max(self.grid_y) - min(self.grid_y)
        if ptp < 0.12:
            return

        # 1. Try persistent PatternLibrary first
        if self.library.patterns:
            best_pat: Optional[FishPattern] = None
            best_rmse = 999.0
            best_scale = 1.0
            best_phase = 0.0

            is_early = t_rel < 2.8
            for pat in self.library.patterns:
                s, ph, rmse = _match_series_against_pattern(
                    self.grid_y,
                    pat,
                    speed_scales=(0.76, 0.82, 0.88, 0.94, 1.0, 1.06, 1.12, 1.20, 1.28),
                    dt=self.dt_grid,
                    is_start_aligned=is_early,
                )
                if rmse < best_rmse:
                    best_rmse = rmse
                    best_pat = pat
                    best_scale = s
                    best_phase = ph

            if best_pat is not None and best_rmse <= self.lock_rmse_threshold:
                self.locked_pattern = best_pat
                self.locked_scale = best_scale
                self.locked_phase_sec = best_phase
                self.confidence = _clamp(1.0 - (best_rmse / (self.lock_rmse_threshold * 1.30)), 0.35, 1.0)
                self._rolling_err = best_rmse
                self._diverge_streak = 0
                self._last_refine_t = t_rel
                label = f"{best_pat.pattern_id} ({best_pat.fish_name})" if best_pat.fish_name else best_pat.pattern_id
                logger.info(
                    f"Locked onto learned pattern '{label}' "
                    f"@ t={t_rel:.2f}s (rmse={best_rmse:.3f}, speed={best_scale:.2f}x, conf={self.confidence:.2f})."
                )
                return

        # 2. Fallback: live self-loop detection within the current fight (for brand-new fish!)
        if len(self.grid_y) >= 160:  # >= 3.2s of data
            res = detect_loop_period(self.grid_y, dt_grid=self.dt_grid, min_period_sec=1.2, max_period_sec=8.0)
            if res is not None:
                period_sec, rmse = res
                if rmse <= 0.034:
                    self.locked_period_sec = period_sec
                    self.confidence = _clamp(1.0 - (rmse / 0.048), 0.40, 0.95)
                    self._rolling_err = rmse
                    self._diverge_streak = 0
                    logger.info(
                        f"Detected live repeating fish loop T={period_sec:.2f}s @ t={t_rel:.2f}s (rmse={rmse:.3f})."
                    )

    def _eval_current(self, t_query: float) -> Optional[float]:
        if self.locked_pattern is not None:
            return self.locked_pattern.eval_at(
                t_query,
                speed_scale=self.locked_scale,
                phase_offset_sec=self.locked_phase_sec,
            )

        if self.locked_period_sec is not None and self.grid_y:
            t_back = t_query - self.locked_period_sec
            while t_back > (len(self.grid_y) - 1) * self.dt_grid:
                t_back -= self.locked_period_sec
            if t_back >= 0.0:
                return _eval_array_interpolated(self.grid_y, t_back / self.dt_grid, wrap=False)

        return None

    def predict_horizon(
        self, t_rel: float, horizon_sec: float = 0.14
    ) -> Optional[Tuple[float, float, float]]:
        """
        Compute pattern-predicted *differential* horizon guidance anchored to live fish_y:
          (delta_future, planned_velocity, effective_confidence)
        Never forces chasing a stale template if live_fish_y differs from y_pat(t).
        """
        if self.confidence <= 0.30 or horizon_sec <= 0.02:
            return None

        y_now = self._eval_current(t_rel)
        y_mid = self._eval_current(t_rel + 0.50 * horizon_sec)
        y_end = self._eval_current(t_rel + horizon_sec)
        if y_now is None or y_mid is None or y_end is None:
            return None

        eff_conf = self.confidence
        if self._last_live_y is not None:
            live_err = abs(self._last_live_y - y_now)
            if live_err > 0.045:
                return None
            eff_conf *= max(0.0, 1.0 - (live_err / 0.045))

        delta_fut = (0.50 * y_mid + 0.50 * y_end) - y_now
        v_plan = (y_end - y_now) / horizon_sec
        return (delta_fut, v_plan, eff_conf)
