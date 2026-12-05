import os
import unittest
import tempfile
import shutil

from autobtd6.tools.migrator import PlanMigrator
from autobtd6.game.plan import PlanLoader


class TestPlanMigrator(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.sample_ini = os.path.join(self.test_dir, "test_map.ini")
        with open(self.sample_ini, "w") as f:
            f.write("""
[6]
place1 = ninja,1600,1000
upgrade1 = 1600,1000,101
start = True
""")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_migration_to_yaml_or_json(self):
        migrator = PlanMigrator(gameplans_dir=self.test_dir)
        migrated_path = migrator.migrate_file(self.sample_ini, overwrite=True)

        self.assertTrue(os.path.exists(migrated_path))

        # Load back with PlanLoader to verify round and coordinate normalization
        loader = PlanLoader()
        plan = loader.load(migrated_path)

        self.assertEqual(plan.map_name, "test_map")
        actions = plan.get_actions_for_round(6)
        self.assertEqual(len(actions), 3)

        # 1600 / 3200 = 0.5, 1000 / 2000 = 0.5
        place_act = actions[0]
        self.assertEqual(place_act.tower, "ninja")
        self.assertAlmostEqual(place_act.pos[0], 0.5, places=3)
        self.assertAlmostEqual(place_act.pos[1], 0.5, places=3)


if __name__ == "__main__":
    unittest.main()
