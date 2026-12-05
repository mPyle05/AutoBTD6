import math
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from autobtd6.core.coords import CoordinateMapper
from autobtd6.game.fish_patterns import PatternLibrary
from autobtd6.game.fishing import (
    FastMouseController,
    FishingBot,
    FishingProfile,
    parse_catch_card_text,
)


def _make_wave_samples(duration: float = 4.6, period: float = 2.0, amp: float = 0.28, center: float = 0.50, fps: int = 60):
    steps = int(duration * fps)
    samples = []
    for i in range(steps):
        t = i / fps
        y = center + amp * math.sin((2.0 * math.pi * t) / period)
        samples.append((t, max(0.05, min(0.95, y))))
    return samples


class TestCatchCardParsing(unittest.TestCase):
    def test_parses_stylized_blione_card_text(self):
        name, weight, is_card = parse_catch_card_text("BLIone\nWEIGHT: 0.02KG . 280")
        self.assertTrue(is_card)
        self.assertIsNotNone(name)
        self.assertIn("blione", name.lower())
        self.assertIsNotNone(weight)
        self.assertAlmostEqual(weight, 0.02, places=3)

    def test_parses_multiword_species_and_stylized_weight_label(self):
        name, weight, is_card = parse_catch_card_text("TRUE SUN COD\nWeIGHT: 1.45 KG\n500")
        self.assertTrue(is_card)
        self.assertIsNotNone(name)
        self.assertEqual(name.lower(), "true sun cod")
        self.assertIsNotNone(weight)
        self.assertAlmostEqual(weight, 1.45, places=3)

    def test_rejects_blank_or_non_card_text(self):
        self.assertEqual(parse_catch_card_text(""), (None, None, False))
        self.assertEqual(parse_catch_card_text("PLAY\nHEROES\nEVENTS"), (None, None, False))


class TestSpeciesPatternClassification(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="autobtd6_fish_cls_")

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_record_session_assigns_species_and_tracks_weight_bounds(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        samples = _make_wave_samples()

        p1 = lib.record_session(
            samples,
            overlap_pct=88.0,
            capture_hz=120.0,
            outcome="caught",
            fish_name="BLIone",
            weight_kg=0.02,
        )
        p2 = lib.record_session(
            samples,
            overlap_pct=92.0,
            capture_hz=120.0,
            outcome="caught",
            fish_name="BLIone",
            weight_kg=0.14,
        )

        self.assertIsNotNone(p1)
        self.assertIsNotNone(p2)
        self.assertEqual(len(lib.patterns), 1)
        self.assertEqual(p2.pattern_id, p1.pattern_id)
        self.assertIsNotNone(p2.fish_name)
        self.assertIn("blione", p2.fish_name.lower())
        self.assertAlmostEqual(p2.min_weight_kg, 0.02, places=3)
        self.assertAlmostEqual(p2.max_weight_kg, 0.14, places=3)

        reloaded = PatternLibrary(base_dir=self.tmp_dir)
        self.assertEqual(len(reloaded.patterns), 1)
        rp = reloaded.patterns[0]
        self.assertEqual(rp.fish_name, p2.fish_name)
        self.assertAlmostEqual(rp.min_weight_kg, 0.02, places=3)
        self.assertAlmostEqual(rp.max_weight_kg, 0.14, places=3)

    def test_backfills_species_onto_previously_unnamed_pattern(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        samples = _make_wave_samples()

        unnamed = lib.record_session(
            samples,
            overlap_pct=85.0,
            capture_hz=110.0,
            outcome="caught",
        )
        self.assertIsNotNone(unnamed)
        self.assertIsNone(unnamed.fish_name)

        labeled = lib.record_session(
            samples,
            overlap_pct=90.0,
            capture_hz=120.0,
            outcome="caught",
            fish_name="BLIone",
            weight_kg=0.05,
        )
        self.assertEqual(len(lib.patterns), 1)
        self.assertEqual(labeled.pattern_id, unnamed.pattern_id)
        self.assertIsNotNone(labeled.fish_name)
        self.assertIn("blione", labeled.fish_name.lower())
        self.assertAlmostEqual(labeled.min_weight_kg, 0.05, places=3)

    def test_distinct_species_stay_separate_and_1char_typo_merges(self):
        lib = PatternLibrary(base_dir=self.tmp_dir)
        samples = _make_wave_samples()

        p_a = lib.record_session(
            samples, overlap_pct=85.0, capture_hz=120.0, outcome="caught",
            fish_name="Red Snapper", weight_kg=1.20,
        )
        p_b = lib.record_session(
            samples, overlap_pct=86.0, capture_hz=120.0, outcome="caught",
            fish_name="Blue Marlin", weight_kg=4.50,
        )
        self.assertEqual(len(lib.patterns), 2)
        self.assertNotEqual(p_a.pattern_id, p_b.pattern_id)

        p_a_typo = lib.record_session(
            samples, overlap_pct=89.0, capture_hz=120.0, outcome="caught",
            fish_name="Red Snappar", weight_kg=1.35,
        )
        self.assertEqual(len(lib.patterns), 2)
        self.assertEqual(p_a_typo.pattern_id, p_a.pattern_id)


class TestPostCatchAndCursorWorkflow(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="autobtd6_fish_bot_")
        self.mapper = CoordinateMapper((100, 100, 1920, 1080))

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_ensure_safe_cursor_moves_directly_when_out_of_bounds(self):
        mouse = MagicMock()
        lib = PatternLibrary(base_dir=self.tmp_dir)
        profile = FishingProfile(patterns_dir=self.tmp_dir)
        bot = FishingBot(
            profile=profile,
            coord_mapper=self.mapper,
            mouse=mouse,
            grabber=MagicMock(),
            pattern_library=lib,
        )

        with patch("pyautogui.position", return_value=(10, 10)):
            bot._ensure_safe_cursor_in_window()
        mouse.move_to.assert_called_once()
        tx, ty = mouse.move_to.call_args[0][0]
        self.assertTrue(100 <= tx <= 2020)
        self.assertTrue(100 <= ty <= 1180)

        mouse.reset_mock()
        with patch("pyautogui.position", return_value=(900, 600)):
            bot._ensure_safe_cursor_in_window()
        mouse.move_to.assert_not_called()

    def test_dismiss_post_catch_clicks_and_classifies_pending_pattern(self):
        import numpy as np

        mouse = MagicMock()
        grabber = MagicMock()
        card_frame = np.zeros((400, 600, 3), dtype=np.uint8)
        cast_frame = np.zeros((400, 600, 3), dtype=np.uint8)
        cast_frame[312:344, 300:360] = (255, 162, 0)
        grabber.grab_frame.side_effect = [(card_frame, False), (cast_frame, False)]

        lib = PatternLibrary(base_dir=self.tmp_dir)
        profile = FishingProfile(
            patterns_dir=self.tmp_dir,
            button_roi_norm=(0.48, 0.76, 0.14, 0.12),
        )
        bot = FishingBot(
            profile=profile,
            coord_mapper=self.mapper,
            mouse=mouse,
            grabber=grabber,
            pattern_library=lib,
        )
        bot._is_running = True
        bot._pending_catch = {
            "samples": _make_wave_samples(),
            "overlap_pct": 91.0,
            "capture_hz": 120.0,
            "matched_pattern_id": None,
            "active_dur": 4.6,
            "clicks_per_sec": 1.2,
        }

        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.read_catch_card_in_frame", return_value=("BLIone", 0.02, True)),
            patch.object(bot, "sync_window"),
        ):
            name, weight, confirmed = bot._dismiss_post_catch()
            learned = bot._finalize_pending_catch(
                fish_name=name,
                weight_kg=weight,
                confirmed_caught=confirmed,
            )

        self.assertTrue(confirmed)
        self.assertEqual(name, "BLIone")
        self.assertAlmostEqual(weight, 0.02, places=3)
        mouse.click.assert_called_once()
        click_pos = mouse.click.call_args[0][0]
        self.assertEqual(click_pos, self.mapper.norm_to_screen(0.50, 0.32))

        self.assertIsNotNone(learned)
        self.assertIn("blione", learned.fish_name.lower())
        self.assertAlmostEqual(learned.min_weight_kg, 0.02, places=3)
        self.assertEqual(learned.caught_count, 1)

    def test_dismiss_exits_cleanly_when_cast_returns_without_card(self):
        import numpy as np

        mouse = MagicMock()
        grabber = MagicMock()
        # Real frame with orange Cast button inside button_roi_norm (0.50..0.58, 0.78..0.86), RGB mode
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        dummy_frame[79:85, 51:57] = (255, 162, 0)
        grabber.grab_frame.return_value = (dummy_frame, False)

        lib = PatternLibrary(base_dir=self.tmp_dir)
        profile = FishingProfile(
            patterns_dir=self.tmp_dir,
            button_roi_norm=(0.50, 0.78, 0.08, 0.08),
        )
        bot = FishingBot(
            profile=profile,
            coord_mapper=self.mapper,
            mouse=mouse,
            grabber=grabber,
            pattern_library=lib,
        )
        bot._is_running = True

        # Advance perf_counter past the 0.65s fade-in grace period across polls
        times = [100.0, 100.8, 100.8, 101.0, 101.0, 101.2]
        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.time.perf_counter", side_effect=times),
            patch("autobtd6.game.fishing.read_catch_card_in_frame", return_value=(None, None, False)),
            patch.object(bot, "sync_window"),
        ):
            name, weight, confirmed = bot._dismiss_post_catch()

        self.assertFalse(confirmed)
        self.assertIsNone(name)
        self.assertIsNone(weight)
        mouse.click.assert_not_called()

    def test_cast_detector_ignores_midscreen_orange_sunburst_or_bananas(self):
        import numpy as np
        from autobtd6.game.fishing import auto_detect_cast_button_in_frame

        frame = np.zeros((400, 600, 3), dtype=np.uint8)
        # Bright orange bananas/sunburst blob in middle row band (y=0.51)
        frame[195:225, 340:400] = (255, 162, 0)
        detected = auto_detect_cast_button_in_frame(frame, FishingProfile(), is_bgr=False)
        self.assertIsNone(detected)

    def test_print_patterns_summary_displays_species_and_weight_range(self):
        import contextlib
        import io

        lib = PatternLibrary(base_dir=self.tmp_dir)
        samples = _make_wave_samples()
        lib.record_session(
            samples, overlap_pct=88.0, capture_hz=120.0, outcome="caught",
            fish_name="BLIone", weight_kg=0.02,
        )
        lib.record_session(
            samples, overlap_pct=92.0, capture_hz=120.0, outcome="caught",
            fish_name="BLIone", weight_kg=0.14,
        )
        bot = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir),
            coord_mapper=self.mapper,
            mouse=MagicMock(),
            grabber=MagicMock(),
            pattern_library=lib,
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bot.print_patterns_summary()
        output = buf.getvalue()
        self.assertIn("BLIONE", output)
        self.assertIn("0.02..0.14 kg", output)

    def test_extract_meter_rejects_non_cyan_pond_water_and_background(self):
        import numpy as np
        from autobtd6.game.fishing import extract_meter_reading

        # Realistic blue river/water RGB (60, 150, 215) + orange canyon + white bar must NOT trigger fish_y
        water_frame = np.zeros((300, 90, 3), dtype=np.uint8)
        water_frame[:, :] = (60, 150, 215)
        water_frame[140:200, 20:70] = (245, 245, 245)
        water_reading = extract_meter_reading(water_frame, FishingProfile(), is_bgr=False)
        self.assertIsNone(water_reading.fish_y)

        # Genuine cyan fish RGB (0, 174, 255) IS detected cleanly
        fish_frame = water_frame.copy()
        fish_frame[85:102, 32:58] = (0, 174, 255)
        fish_reading = extract_meter_reading(fish_frame, FishingProfile(), is_bgr=False)
        self.assertIsNotNone(fish_reading.bar_center)
        self.assertIsNotNone(fish_reading.fish_y)
        self.assertAlmostEqual(fish_reading.fish_y, 93.0, delta=1.5)

    def test_dismiss_clicks_green_continue_modal_when_present(self):
        import numpy as np

        mouse = MagicMock()
        grabber = MagicMock()
        frame = np.zeros((400, 600, 3), dtype=np.uint8)
        # Green Continue button in lower center crop (y=0.55..0.95, x=0.25..0.75)
        frame[300:340, 250:350] = (86, 206, 0)
        cast_frame = np.zeros((400, 600, 3), dtype=np.uint8)
        cast_frame[310:345, 310:370] = (255, 162, 0)
        grabber.grab_frame.side_effect = [(frame, False), (cast_frame, False)]

        bot = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir),
            coord_mapper=CoordinateMapper((0, 0, 600, 400)),
            mouse=mouse,
            grabber=grabber,
            pattern_library=PatternLibrary(base_dir=self.tmp_dir),
        )
        bot._is_running = True

        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.read_catch_card_in_frame", return_value=(None, None, False)),
            patch.object(bot, "sync_window"),
        ):
            bot._dismiss_post_catch()

        mouse.click.assert_called_once()
        cx, cy = mouse.click.call_args[0][0]
        self.assertTrue(240 <= cx <= 360)
        self.assertTrue(290 <= cy <= 350)

    def test_catch_fish_bridges_short_occlusion_while_bar_remains_visible(self):
        mouse = MagicMock()
        grabber = MagicMock()
        grabber.grab_frame.return_value = (object(), True)

        lib = PatternLibrary(base_dir=self.tmp_dir)
        bot = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir, miss_release_sec=0.09, miss_exit_sec=0.30),
            coord_mapper=self.mapper,
            mouse=mouse,
            grabber=grabber,
            pattern_library=lib,
        )
        bot._is_running = True

        full_reading = MagicMock(
            fish_y=200.0, bar_center=205.0, bar_top=175.0, bar_bottom=235.0, bar_height=60.0, frame_height=400
        )
        bar_only = MagicMock(
            fish_y=None, bar_center=210.0, bar_top=180.0, bar_bottom=240.0, bar_height=60.0, frame_height=400
        )
        gone_reading = MagicMock(
            fish_y=None, bar_center=None, bar_top=None, bar_bottom=None, bar_height=None, frame_height=400
        )

        # Fish disappears at t=10.45 while bar stays visible (0.35s > miss_exit_sec=0.30, < 0.85s),
        # then returns at t=10.50 before meter genuinely closes at t=11.40
        readings = [full_reading, bar_only, full_reading, gone_reading]
        ticks = [10.0, 10.10, 10.10, 10.45, 10.45, 10.50, 10.50, 11.40, 11.40]
        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.time.perf_counter", side_effect=ticks),
            patch("autobtd6.game.fishing.extract_meter_reading", side_effect=readings),
            patch("pyautogui.position", return_value=(1100, 850)),
        ):
            ok = bot.catch_fish()

        self.assertTrue(ok)
        self.assertEqual(len(bot._pending_catch["samples"]), 2)

    def test_dismiss_resumes_immediately_if_real_tall_meter_is_still_active(self):
        import numpy as np

        mouse = MagicMock()
        grabber = MagicMock()
        # Full frame containing a genuine tall active bar + cyan fish inside default meter ROI
        frame = np.zeros((400, 600, 3), dtype=np.uint8)
        mx0, my0, mw, mh = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir),
            coord_mapper=CoordinateMapper((0, 0, 600, 400)),
            mouse=mouse,
            grabber=grabber,
            pattern_library=PatternLibrary(base_dir=self.tmp_dir),
        )._active_meter_roi()
        rx0, rx1 = int(mx0 * 600), int((mx0 + mw) * 600)
        ry0, ry1 = int(my0 * 400), int((my0 + mh) * 400)
        sub_h = ry1 - ry0
        frame[ry0 + int(0.40 * sub_h) : ry0 + int(0.60 * sub_h), rx0 + 10 : rx1 - 10] = (240, 240, 240)
        frame[ry0 + int(0.25 * sub_h) : ry0 + int(0.32 * sub_h), rx0 + 12 : rx1 - 12] = (0, 174, 255)
        grabber.grab_frame.return_value = (frame, False)

        bot = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir),
            coord_mapper=CoordinateMapper((0, 0, 600, 400)),
            mouse=mouse,
            grabber=grabber,
            pattern_library=PatternLibrary(base_dir=self.tmp_dir),
        )
        bot._is_running = True

        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.read_catch_card_in_frame", return_value=(None, None, False)),
            patch.object(bot, "sync_window"),
        ):
            name, weight, confirmed = bot._dismiss_post_catch()

        self.assertFalse(confirmed)
        self.assertIsNone(name)
        self.assertTrue(bot._resumed_active_meter)
        mouse.click.assert_not_called()

    def test_soft_active_recovery_handles_white_blended_fish_and_dimmer_bar(self):
        import numpy as np
        from autobtd6.game.fishing import extract_meter_reading

        frame = np.zeros((300, 90, 3), dtype=np.uint8)
        frame[:, :] = (60, 150, 215)  # pond water backdrop
        frame[150:205, 20:70] = (196, 196, 196)  # slightly shaded white bar
        frame[88:104, 32:58] = (72, 208, 252)  # white-blended cyan fish

        strict = extract_meter_reading(frame, FishingProfile(), is_bgr=False, allow_soft_active=False)
        self.assertIsNone(strict.fish_y)

        soft = extract_meter_reading(frame, FishingProfile(), is_bgr=False, allow_soft_active=True)
        self.assertIsNotNone(soft.bar_center)
        self.assertIsNotNone(soft.fish_y)
        self.assertAlmostEqual(soft.fish_y, 95.5, delta=1.5)

    def test_catch_fish_relocks_shifted_meter_mid_fight_before_exiting(self):
        mouse = MagicMock()
        grabber = MagicMock()
        grabber.grab_frame.return_value = (object(), True)

        lib = PatternLibrary(base_dir=self.tmp_dir)
        bot = FishingBot(
            profile=FishingProfile(patterns_dir=self.tmp_dir, miss_release_sec=0.05, miss_exit_sec=0.20),
            coord_mapper=self.mapper,
            mouse=mouse,
            grabber=grabber,
            pattern_library=lib,
        )
        bot._is_running = True

        full_reading = MagicMock(
            fish_y=200.0, bar_center=205.0, bar_top=175.0, bar_bottom=235.0, bar_height=60.0, frame_height=400
        )
        gone_reading = MagicMock(
            fish_y=None, bar_center=None, bar_top=None, bar_bottom=None, bar_height=None, frame_height=400
        )

        # Meter misses at t=10.40 -> full-screen rescan relocks -> meter tracks again -> genuinely closes at t=11.30
        readings = [full_reading, gone_reading, full_reading, gone_reading]
        ticks = [10.0, 10.10, 10.10, 10.40, 10.40, 10.45, 10.45, 11.30]
        new_roi = (0.60, 0.10, 0.10, 0.65)
        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.time.perf_counter", side_effect=ticks),
            patch("autobtd6.game.fishing.extract_meter_reading", side_effect=readings),
            patch("autobtd6.game.fishing.auto_detect_meter_in_frame", side_effect=[new_roi, None]),
            patch("pyautogui.position", return_value=(1100, 850)),
        ):
            ok = bot.catch_fish()

        self.assertTrue(ok)
        self.assertEqual(bot.profile.meter_roi_norm, new_roi)
        self.assertEqual(len(bot._pending_catch["samples"]), 2)

    def test_read_catch_card_falls_back_when_species_clipped_above_primary(self):
        import numpy as np
        from autobtd6.game.fishing import read_catch_card_in_frame

        # White text positioned at y=0.14..0.19 so primary (0.18..0.70) sees bottom WEIGHT line without top species
        frame = np.zeros((200, 300, 3), dtype=np.uint8)
        frame[24:40, 100:200] = (255, 255, 255)  # top species + weight region in fallback (0.10..0.78)
        with patch(
            "autobtd6.game.fishing._ocr_white_text_crop",
            side_effect=[(None, 0.55, True), ("OLD BOTTLE", 0.55, True)],
        ) as mock_ocr:
            name, weight, is_card = read_catch_card_in_frame(frame, is_bgr=False)

        self.assertEqual(mock_ocr.call_count, 2)
        self.assertTrue(is_card)
        self.assertEqual(name, "OLD BOTTLE")
        self.assertAlmostEqual(weight, 0.55, places=3)

    def test_dismiss_retries_click_until_cast_button_reappears(self):
        import numpy as np

        mouse = MagicMock()
        grabber = MagicMock()
        card_frame = np.zeros((400, 600, 3), dtype=np.uint8)
        cast_frame = np.zeros((400, 600, 3), dtype=np.uint8)
        cast_frame[312:344, 300:360] = (255, 162, 0)

        def _fake_grab(norm_roi=None):
            if mouse.click.call_count >= 2:
                return (cast_frame, False)
            return (card_frame, False)

        grabber.grab_frame.side_effect = _fake_grab

        bot = FishingBot(
            profile=FishingProfile(
                patterns_dir=self.tmp_dir,
                button_roi_norm=(0.48, 0.76, 0.14, 0.12),
            ),
            coord_mapper=CoordinateMapper((0, 0, 600, 400)),
            mouse=mouse,
            grabber=grabber,
            pattern_library=PatternLibrary(base_dir=self.tmp_dir),
        )
        bot._is_running = True

        with (
            patch("autobtd6.game.fishing.time.sleep", return_value=None),
            patch("autobtd6.game.fishing.read_catch_card_in_frame", return_value=("HEERMITCRAB", 150.0, True)),
            patch.object(bot, "sync_window"),
        ):
            name, weight, confirmed = bot._dismiss_post_catch()

        self.assertTrue(confirmed)
        self.assertEqual(name, "HEERMITCRAB")
        self.assertAlmostEqual(weight, 150.0, places=3)
        self.assertEqual(mouse.click.call_count, 2)


if __name__ == "__main__":
    unittest.main()
