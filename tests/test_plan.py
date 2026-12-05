import os
import unittest
import tempfile

from autobtd6.core.coords import CoordinateMapper
from autobtd6.game.plan import PlanLoader, ActionType


class TestPlanLoader(unittest.TestCase):
    def setUp(self):
        self.coord_mapper = CoordinateMapper(base_resolution=(3200, 2000))
        self.loader = PlanLoader(self.coord_mapper)

    def test_load_existing_ini(self):
        # Test loading ravine.ini from the repository
        ravine_path = os.path.join("gameplans", "ravine.ini")
        if os.path.exists(ravine_path):
            plan = self.loader.load(ravine_path)
            self.assertEqual(plan.map_name, "ravine")

            # Round 6 should have place and upgrade actions
            actions = plan.get_actions_for_round(6)
            self.assertGreater(len(actions), 0)

            # Check that coordinates are normalized (0.0 - 1.0)
            for act in actions:
                if act.pos:
                    self.assertGreaterEqual(act.pos[0], 0.0)
                    self.assertLessEqual(act.pos[0], 1.0)
                    self.assertGreaterEqual(act.pos[1], 0.0)
                    self.assertLessEqual(act.pos[1], 1.0)

    def test_out_of_order_ini_keys(self):
        # Ensure that place2 before place1 does not cause parser to break
        ini_content = """
[10]
place2 = alch,1000,1000
place1 = ninja,500,500
upgrade1 = 500,500,201
start = True
"""
        with tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False) as f:
            f.write(ini_content)
            tmp_path = f.name

        try:
            plan = self.loader.load(tmp_path)
            actions = plan.get_actions_for_round(10)

            # Should contain 2 places, 1 upgrade, 1 start = 4 actions
            self.assertEqual(len(actions), 4)

            # Place 1 (ninja) should come before Place 2 (alch)
            places = [a for a in actions if a.action_type == ActionType.PLACE]
            self.assertEqual(len(places), 2)
            self.assertEqual(places[0].tower, "ninja")
            self.assertEqual(places[1].tower, "alch")

            # Check upgrade parsing
            upgrades = [a for a in actions if a.action_type == ActionType.UPGRADE]
            self.assertEqual(len(upgrades), 1)
            self.assertEqual(upgrades[0].paths, [2, 0, 1])

            # Check start flag
            starts = [a for a in actions if a.action_type == ActionType.START]
            self.assertEqual(len(starts), 1)
        finally:
            os.remove(tmp_path)

    def test_round_range_matching(self):
        ini_content = """
[15-20]
start = True
"""
        with tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False) as f:
            f.write(ini_content)
            tmp_path = f.name

        try:
            plan = self.loader.load(tmp_path)
            self.assertEqual(len(plan.get_actions_for_round(14)), 0)
            self.assertEqual(len(plan.get_actions_for_round(15)), 1)
            self.assertEqual(len(plan.get_actions_for_round(18)), 1)
            self.assertEqual(len(plan.get_actions_for_round(20)), 1)
            self.assertEqual(len(plan.get_actions_for_round(21)), 0)
        finally:
            os.remove(tmp_path)


if __name__ == "__main__":
    unittest.main()
