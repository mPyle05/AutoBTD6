import glob
import math
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock

from autobtd6.core.coords import CoordinateMapper
from autobtd6.game.fish_patterns import (
    OnlinePatternPredictor,
    PatternLibrary,
    detect_loop_period,
    resample_trace,
)
from autobtd6.game.fishing import (
    BarController,
    FishingBot,
    FishingProfile,
    aspect_button_fallback_norm,
    aspect_meter_fallback_norm,
    extract_meter_reading_from_row_counts,
    find_contiguous_1d_clusters,
)


def _simulate_catch(controller: BarController, fish_fn, v_up: float = 0.85, v_down: float = 0.75,
                    tau_ramp: float = 0.0, bar_height: float = 0.16, duration: float = 6.0, fps: int = 120,
                    predictor: OnlinePatternPredictor = None, library: PatternLibrary = None,
                    horizon_sec: float = 0.08) -> tuple[float, float]:
    """
    Simulate BTD6 vertical catch bar dynamics (steady upward velocity when holding,
    steady/ramped downward velocity when released) against fish_fn(t).
    Returns (overlap_fraction, clicks_per_sec) after 0.6s warmup.
    """
    controller.reset()
    if predictor is not None:
        predictor.reset()

    dt = 1.0 / fps
    bar_y = fish_fn(0.0)
    bar_v = 0.0
    half_h = bar_height * 0.5

    warmup_steps = int(0.6 * fps)
    total_steps = int(duration * fps)
    inside = 0
    counted = 0
    samples = []

    for step in range(total_steps):
        t = step * dt
        fish_y = fish_fn(t)
        samples.append((t, fish_y))

        hint = None
        if predictor is not None:
            predictor.observe(t, fish_y)
            hint = predictor.predict_horizon(t, horizon_sec=horizon_sec)

        hold = controller.update(bar_y, fish_y, t, pattern_hint=hint, bar_height=bar_height)

        target_v = -v_up if hold else v_down
        if tau_ramp <= 0.0:
            bar_v = target_v
        else:
            bar_v += (target_v - bar_v) / tau_ramp * dt
        bar_y += bar_v * dt

        if bar_y < half_h:
            bar_y = half_h
            if bar_v < 0:
                bar_v = 0.0
        elif bar_y > 1.0 - half_h:
            bar_y = 1.0 - half_h
            if bar_v > 0:
                bar_v = 0.0

        if step >= warmup_steps:
            counted += 1
            if abs(fish_y - bar_y) <= half_h:
                inside += 1

    acc = inside / max(1, counted)
    clicks_per_sec = (controller.toggle_count / 2.0) / max(0.5, duration)
    if library is not None:
        library.record_session(samples, overlap_pct=acc * 100.0, capture_hz=float(fps), outcome="caught")
    return acc, clicks_per_sec


class TestFishingGeometry(unittest.TestCase):
    def test_aspect_fallbacks_enclose_verified_3440x1440_regions(self):
        # Verified 3440x1440 raw regions: meter (1850, 236, 105, 717), button (1904, 1157, 1, 58)
        mx, my, mw, mh = aspect_meter_fallback_norm(3440, 1440)
        mapper = CoordinateMapper(client_rect=(0, 0, 3440, 1440))
        rx, ry, rw, rh = mapper.norm_rect_to_screen(mx, my, mw, mh)

        self.assertLessEqual(rx, 1850)
        self.assertGreaterEqual(rx + rw, 1850 + 105)
        self.assertLessEqual(ry, 236)
        self.assertGreaterEqual(ry + rh, 236 + 717)

        bx, by = aspect_button_fallback_norm(3440, 1440)
        sbx, sby = mapper.norm_to_screen(bx, by)
        self.assertAlmostEqual(sbx, 1904, delta=6)
        self.assertGreaterEqual(sby, 1157)
        self.assertLessEqual(sby, 1157 + 58)

    def test_aspect_fallbacks_valid_across_monitors_and_resolutions(self):
        for w, h in [(1920, 1080), (2560, 1440), (3200, 2000), (1828, 1142)]:
            mx, my, mw, mh = aspect_meter_fallback_norm(w, h)
            self.assertGreaterEqual(mx, 0.0)
            self.assertGreaterEqual(my, 0.0)
            self.assertLessEqual(mx + mw, 1.0001)
            self.assertLessEqual(my + mh, 1.0001)
            bx, by = aspect_button_fallback_norm(w, h)
            self.assertGreater(bx, 0.5)
            self.assertGreater(by, 0.7)

    def test_profile_calibration_json_round_trip(self):
        p = FishingProfile(
            meter_roi_norm=(0.51, 0.12, 0.08, 0.62),
            button_roi_norm=(0.52, 0.80, 0.06, 0.05),
            button_pos_norm=(0.55, 0.825),
        )
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            path = tmp.name
        try:
            p.save_json(path)
            loaded = FishingProfile.from_json(path)
            self.assertEqual(loaded.meter_roi_norm, p.meter_roi_norm)
            self.assertEqual(loaded.button_roi_norm, p.button_roi_norm)
            self.assertEqual(loaded.button_pos_norm, p.button_pos_norm)
        finally:
            if os.path.exists(path):
                os.remove(path)


class TestMeterExtraction(unittest.TestCase):
    def test_contiguous_1d_clusters_bridges_small_gaps(self):
        weights = [0, 5, 6, 0, 7, 0, 0, 0, 8, 9, 0]
        clusters = find_contiguous_1d_clusters(weights, min_row_weight=3, max_gap=1)
        self.assertEqual(clusters, [(1, 4, 18), (8, 9, 17)])

    def test_rejects_thin_white_border_and_stray_blue_noise(self):
        fh, fw = 200, 80
        # 4px thin track border across all rows, plus actual 36px-wide catch bar at rows 70..110
        white_rows = [4] * fh
        for y in range(70, 111):
            white_rows[y] = 36

        # Stray 1px blue artifact at row 185, real 12px-wide fish at rows 50..58
        fish_rows = [0] * fh
        fish_rows[185] = 1
        for y in range(50, 59):
            fish_rows[y] = 12

        reading = extract_meter_reading_from_row_counts(fish_rows, white_rows, frame_width=fw)
        self.assertIsNotNone(reading.bar_center)
        self.assertAlmostEqual(reading.bar_center, 90.0, delta=0.5)
        self.assertAlmostEqual(reading.bar_height, 41.0, delta=0.5)
        self.assertIsNotNone(reading.fish_y)
        self.assertAlmostEqual(reading.fish_y, 54.0, delta=0.5)

    def test_bridges_interior_fish_occlusion_in_white_bar(self):
        fh, fw = 200, 80
        white_rows = [0] * fh
        fish_rows = [0] * fh

        # Bar actually spans 60..120 (center=90), but fish blocks rows 85..95 cleanly
        for y in range(60, 85):
            white_rows[y] = 35
        for y in range(85, 96):
            fish_rows[y] = 20
        for y in range(96, 121):
            white_rows[y] = 35

        reading = extract_meter_reading_from_row_counts(fish_rows, white_rows, frame_width=fw)
        self.assertIsNotNone(reading.bar_center)
        self.assertAlmostEqual(reading.bar_center, 90.0, delta=1.0)
        self.assertAlmostEqual(reading.bar_height, 61.0, delta=1.0)

    def test_edge_occlusion_uses_typical_bar_height(self):
        fh, fw = 200, 80
        white_rows = [0] * fh
        fish_rows = [0] * fh

        # Bar spans 60..120 (height=61), fish covers top edge 55..75 leaving white 76..120
        for y in range(76, 121):
            white_rows[y] = 35
        for y in range(55, 76):
            fish_rows[y] = 18

        reading = extract_meter_reading_from_row_counts(
            fish_rows, white_rows, frame_width=fw, typical_bar_h=61.0
        )
        self.assertAlmostEqual(reading.bar_center, 90.0, delta=1.0)


class TestBarControllerPhysics(unittest.TestCase):
    def test_stationary_hover_avoids_rapid_clicking(self):
        ctrl = BarController()
        acc, cps = _simulate_catch(ctrl, lambda t: 0.35, duration=5.0)
        self.assertGreater(acc, 0.99)
        self.assertLessEqual(cps, 4.5)

    def test_smooth_sine_wave_fish_tracking(self):
        ctrl = BarController()
        acc, cps = _simulate_catch(
            ctrl,
            lambda t: 0.50 + 0.30 * math.sin(2.0 * math.pi * 0.30 * t),
            duration=6.0,
        )
        self.assertGreater(acc, 0.98)
        self.assertLessEqual(cps, 4.5)

    def test_erratic_zigzag_fish_tracking(self):
        ctrl = BarController()

        def zigzag(period: float):
            def _fn(t: float) -> float:
                phase = (t % period) / period
                tri = 2.0 * phase if phase < 0.5 else 2.0 * (1.0 - phase)
                return 0.15 + 0.70 * tri
            return _fn

        acc_std, cps_std = _simulate_catch(ctrl, zigzag(3.4), duration=7.0)
        self.assertGreater(acc_std, 0.98)
        self.assertLessEqual(cps_std, 4.0)

        acc_fast, cps_fast = _simulate_catch(ctrl, zigzag(2.4), duration=7.0)
        self.assertGreater(acc_fast, 0.96)
        self.assertLessEqual(cps_fast, 4.0)

    def test_quick_multi_bounce_pattern_with_fast_bar(self):
        lib = PatternLibrary(base_dir=tempfile.mkdtemp())
        try:
            def quick_wave(t: float) -> float:
                # Quick 1.6s repeating pattern similar to logged quick fish_006/fish_007
                return 0.50 + 0.24 * math.sin(2.0 * math.pi * t / 1.6) + 0.10 * math.cos(4.0 * math.pi * t / 1.6)

            lib.record_session([(i * 0.012, quick_wave(i * 0.012)) for i in range(450)], overlap_pct=85.0, outcome="caught")
            pred = OnlinePatternPredictor(lib)
            ctrl = BarController()
            acc, cps = _simulate_catch(
                ctrl, quick_wave, v_up=1.35, v_down=1.20, tau_ramp=0.02, bar_height=0.20,
                duration=7.0, fps=120, predictor=pred, horizon_sec=0.14
            )
            self.assertGreater(acc, 0.94)
            self.assertLessEqual(cps, 4.5)
        finally:
            shutil.rmtree(lib.base_dir, ignore_errors=True)

    def test_robust_across_velocity_speeds_and_ramp_lag(self):
        for v_up, v_dn, tau in [(0.75, 0.65, 0.0), (1.05, 0.90, 0.06), (0.90, 0.75, 0.09)]:
            ctrl = BarController()
            acc, cps = _simulate_catch(
                ctrl,
                lambda t: 0.45 + 0.28 * math.sin(2.0 * math.pi * 0.34 * t),
                v_up=v_up,
                v_down=v_dn,
                tau_ramp=tau,
                duration=6.0,
            )
            self.assertGreater(acc, 0.90)
            self.assertLessEqual(cps, 6.0)


class TestFishingBotSafety(unittest.TestCase):
    def test_stop_and_pause_always_force_release_mouse(self):
        mock_mouse = MagicMock()
        mock_window = MagicMock()
        mock_window.get_client_rect.return_value = (100, 100, 1920, 1080)
        mock_grabber = MagicMock()

        bot = FishingBot(window_mgr=mock_window, mouse=mock_mouse, grabber=mock_grabber)
        bot.toggle_pause()
        mock_mouse.force_release.assert_called()

        mock_mouse.reset_mock()
        bot._is_running = True
        bot.stop()
        self.assertFalse(bot._is_running)
        mock_mouse.force_release.assert_called_once()


class TestFishPatternLearning(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _zigzag_fn(period: float = 2.4):
        def _fn(t: float) -> float:
            phase = (t % period) / period
            tri = 2.0 * phase if phase < 0.5 else 2.0 * (1.0 - phase)
            return 0.15 + 0.70 * tri
        return _fn

    @staticmethod
    def _dash_fn(t: float) -> float:
        c = t % 3.0
        if c < 0.9:
            return 0.20
        if c < 1.3:
            return 0.20 + 0.65 * ((c - 0.9) / 0.4)
        if c < 2.2:
            return 0.85
        if c < 2.6:
            return 0.85 - 0.65 * ((c - 2.2) / 0.4)
        return 0.20

    def test_resample_trace_uniform_grid(self):
        raw = [(0.0, 0.2), (0.03, 0.5), (0.06, 0.8)]
        grid = resample_trace(raw, dt_grid=0.02)
        self.assertEqual(len(grid), 4)
        self.assertAlmostEqual(grid[0], 0.2, places=3)
        self.assertAlmostEqual(grid[-1], 0.8, places=3)

    def test_detect_loop_period_ignores_subharmonic_doubling(self):
        fn = self._zigzag_fn(period=2.4)
        samples = [(i * 0.012, fn(i * 0.012)) for i in range(600)]  # 7.2 seconds
        series = resample_trace(samples, dt_grid=0.02)
        detected = detect_loop_period(series, dt_grid=0.02)
        self.assertIsNotNone(detected)
        period_sec, rmse = detected
        self.assertAlmostEqual(period_sec, 2.4, delta=0.06)
        self.assertLess(rmse, 0.02)

        # Flat stationary trace should not falsely match a periodic loop
        flat = [0.5] * 250
        self.assertIsNone(detect_loop_period(flat, dt_grid=0.02))

    def test_pattern_library_saves_deduplicates_and_reloads(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        fn1 = self._zigzag_fn(period=2.4)
        trace1 = [(i * 0.015, fn1(i * 0.015)) for i in range(400)]  # 6.0s
        pat1 = lib.record_session(trace1, overlap_pct=88.0, capture_hz=66.7, outcome="caught")
        self.assertIsNotNone(pat1)
        self.assertEqual(len(lib.patterns), 1)
        self.assertTrue(pat1.is_periodic)
        self.assertAlmostEqual(pat1.period_sec, 2.4, delta=0.06)

        # Second catch of same fish (slightly faster 1.05x + tiny jitter) merges instead of duplicating
        trace2 = [(i * 0.015, fn1(i * 0.015 * 1.05) + 0.005 * math.sin(i)) for i in range(400)]
        pat2 = lib.record_session(trace2, overlap_pct=96.0, capture_hz=90.0, outcome="caught")
        self.assertIsNotNone(pat2)
        self.assertEqual(len(lib.patterns), 1)
        self.assertEqual(pat2.pattern_id, pat1.pattern_id)
        self.assertEqual(pat2.seen_count, 2)

        # Distinct second fish species creates fish_002
        trace3 = [(i * 0.015, self._dash_fn(i * 0.015)) for i in range(400)]
        pat3 = lib.record_session(trace3, overlap_pct=91.0, capture_hz=90.0, outcome="caught")
        self.assertIsNotNone(pat3)
        self.assertEqual(len(lib.patterns), 2)
        self.assertNotEqual(pat3.pattern_id, pat1.pattern_id)

        # Raw logs saved to disk and library reloads cleanly
        logs = glob.glob(os.path.join(self.tmp_dir, "logs", "catch_*.json"))
        self.assertEqual(len(logs), 3)
        reloaded = PatternLibrary(base_dir=self.tmp_dir)
        self.assertEqual(len(reloaded.patterns), 2)

    def test_online_predictor_locks_early_and_unlocks_on_divergence(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        fn1 = self._zigzag_fn(period=2.4)
        lib.record_session([(i * 0.015, fn1(i * 0.015)) for i in range(400)], overlap_pct=90.0, outcome="caught")
        lib.record_session([(i * 0.015, self._dash_fn(i * 0.015)) for i in range(400)], overlap_pct=90.0, outcome="caught")

        pred = OnlinePatternPredictor(lib)
        # Feed live samples of dash fish at 1.06x speed
        for i in range(180):  # up to ~1.8s
            t = i * 0.01
            pred.observe(t, self._dash_fn(t * 1.06))

        self.assertIsNotNone(pred.locked_pattern)
        self.assertEqual(pred.locked_pattern.pattern_id, "fish_002")
        self.assertGreater(pred.confidence, 0.5)
        hint = pred.predict_horizon(1.79, horizon_sec=0.14)
        self.assertIsNotNone(hint)

        # Single divergent measurement immediately suppresses ghost horizon hint before full unlock
        pred.observe(1.80, 0.05)
        self.assertIsNone(pred.predict_horizon(1.80, horizon_sec=0.14))

        # Sustained divergence unlocks pattern completely
        for j in range(1, 10):
            t = 1.80 + j * 0.01
            pred.observe(t, 0.05)
        self.assertIsNone(pred.locked_pattern)
        self.assertEqual(pred.confidence, 0.0)

    def test_online_predictor_detects_unseen_self_loop_mid_fight(self):
        empty_lib = PatternLibrary(base_dir=self.tmp_dir)
        pred = OnlinePatternPredictor(empty_lib)
        fn = self._zigzag_fn(period=1.8)
        for i in range(420):  # 4.2s (> 2 cycles of 1.8s)
            t = i * 0.01
            pred.observe(t, fn(t))

        self.assertIsNotNone(pred.locked_period_sec)
        self.assertAlmostEqual(pred.locked_period_sec, 1.8, delta=0.08)
        self.assertIsNotNone(pred.predict_horizon(4.2, horizon_sec=0.20))

    def test_learned_pattern_improves_fast_dash_control_calmly(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        fn_zz = self._zigzag_fn(period=2.4)

        # Cold run: learns the sharp 2.4s zigzag fish pattern
        ctrl_cold = BarController()
        acc_cold, cps_cold = _simulate_catch(ctrl_cold, fn_zz, duration=7.0, fps=120, library=lib)
        self.assertEqual(len(lib.patterns), 1)
        self.assertGreater(acc_cold, 0.90)
        self.assertLessEqual(cps_cold, 5.0)

        # Warm run: uses OnlinePatternPredictor + learned pattern horizon anticipation!
        ctrl_warm = BarController()
        pred = OnlinePatternPredictor(lib)
        acc_warm, cps_warm = _simulate_catch(ctrl_warm, fn_zz, duration=7.0, fps=120, predictor=pred)
        self.assertGreater(acc_warm, 0.96)
        self.assertLessEqual(cps_warm, 5.0)

        # Also test rapid dash fish at 1.06x speed variation using learned pattern
        def fast_dash(t: float) -> float:
            c = t % 3.4
            if c < 1.0:
                return 0.20
            if c < 1.7:
                return 0.20 + 0.65 * ((c - 1.0) / 0.7)
            if c < 2.7:
                return 0.85
            return 0.85 - 0.65 * ((c - 2.7) / 0.7)

        lib.record_session([(i * 0.012, fast_dash(i * 0.012)) for i in range(500)], overlap_pct=88.0, outcome="caught")
        ctrl_dash_warm = BarController()
        pred_dash = OnlinePatternPredictor(lib)
        acc_dash_warm, cps_dash = _simulate_catch(
            ctrl_dash_warm, lambda t: fast_dash(t * 1.06), duration=7.0, fps=120, predictor=pred_dash
        )
        self.assertEqual(pred_dash.locked_pattern.pattern_id, "fish_002")
        self.assertGreater(acc_dash_warm, 0.84)
        self.assertLessEqual(cps_dash, 5.0)


if __name__ == "__main__":
    unittest.main()
