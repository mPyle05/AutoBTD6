import unittest
from autobtd6.core.coords import CoordinateMapper


class TestCoordinateMapper(unittest.TestCase):
    def setUp(self):
        # 3200x2000 reference base
        self.mapper = CoordinateMapper(
            client_rect=(0, 0, 3200, 2000),
            base_resolution=(3200, 2000),
        )

    def test_legacy_to_norm(self):
        nx, ny = self.mapper.legacy_to_norm(3200, 2000)
        self.assertEqual(nx, 1.0)
        self.assertEqual(ny, 1.0)

        nx, ny = self.mapper.legacy_to_norm(1600, 1000)
        self.assertEqual(nx, 0.5)
        self.assertEqual(ny, 0.5)

        nx, ny = self.mapper.legacy_to_norm(0, 0)
        self.assertEqual(nx, 0.0)
        self.assertEqual(ny, 0.0)

    def test_norm_to_legacy(self):
        x, y = self.mapper.norm_to_legacy(0.5, 0.5)
        self.assertEqual(x, 1600)
        self.assertEqual(y, 1000)

    def test_norm_to_screen_1080p_window(self):
        # Simulating game running on a 1920x1080 monitor offset at (100, 50)
        mapper_1080p = CoordinateMapper(
            client_rect=(100, 50, 1920, 1080),
            base_resolution=(3200, 2000),
        )

        # Center point
        sx, sy = mapper_1080p.norm_to_screen(0.5, 0.5)
        self.assertEqual(sx, 100 + 960)
        self.assertEqual(sy, 50 + 540)

        # Inverse mapping
        nx, ny = mapper_1080p.screen_to_norm(sx, sy)
        self.assertAlmostEqual(nx, 0.5, places=3)
        self.assertAlmostEqual(ny, 0.5, places=3)

    def test_template_scale(self):
        mapper_1080p = CoordinateMapper(
            client_rect=(0, 0, 1920, 1080),
            base_resolution=(3200, 2000),
        )
        # 1080 / 2000 = 0.54
        self.assertAlmostEqual(mapper_1080p.template_scale, 0.54, places=2)

    def test_norm_rect_to_screen(self):
        mapper_1080p = CoordinateMapper(
            client_rect=(0, 0, 1920, 1080),
            base_resolution=(3200, 2000),
        )
        x, y, w, h = mapper_1080p.norm_rect_to_screen(0.1, 0.2, 0.3, 0.4)
        self.assertEqual(x, int(round(0.1 * 1920)))
        self.assertEqual(y, int(round(0.2 * 1080)))
        self.assertEqual(w, int(round(0.3 * 1920)))
        self.assertEqual(h, int(round(0.4 * 1080)))


if __name__ == "__main__":
    unittest.main()
