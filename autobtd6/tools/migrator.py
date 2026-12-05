"""
Gameplan migration tool for AutoBTD6.
Converts legacy 3200x2000 .ini gameplans into modern normalized .yaml (and .json) plans.
"""

import os
import glob
import json
import logging
from typing import List, Dict, Any

from autobtd6.core.coords import CoordinateMapper
from autobtd6.game.plan import PlanLoader, GamePlan

logger = logging.getLogger("AutoBTD6.Migrator")


class PlanMigrator:
    def __init__(self, gameplans_dir: str = "gameplans"):
        self.gameplans_dir = gameplans_dir
        self.coord_mapper = CoordinateMapper(base_resolution=(3200, 2000))
        self.loader = PlanLoader(self.coord_mapper)

    def plan_to_dict(self, plan: GamePlan) -> Dict[str, Any]:
        """Convert a GamePlan object to structured dictionary."""
        rounds_data: Dict[Any, List[Dict[str, Any]]] = {}

        # Sort round keys (integers first, then ranges)
        sorted_keys = sorted(
            plan.rounds.keys(),
            key=lambda k: int(k) if str(k).isdigit() else 999,
        )

        for round_key in sorted_keys:
            actions = plan.rounds[round_key]
            rounds_data[round_key] = [act.to_dict() for act in actions]

        return {
            "map": plan.map_name,
            "difficulty": plan.difficulty,
            "mode": plan.mode,
            "rounds": rounds_data,
        }

    def migrate_file(self, ini_path: str, overwrite: bool = False) -> str:
        """Migrate a single .ini gameplan to .yaml."""
        base_name = os.path.splitext(os.path.basename(ini_path))[0]
        yaml_path = os.path.join(self.gameplans_dir, f"{base_name}.yaml")

        if os.path.exists(yaml_path) and not overwrite:
            logger.info(f"Skipping {yaml_path} (already exists).")
            return yaml_path

        logger.info(f"Migrating {ini_path} -> {yaml_path}...")
        plan = self.loader.load(ini_path)
        data = self.plan_to_dict(plan)

        try:
            import yaml
            with open(yaml_path, "w", encoding="utf-8") as f:
                yaml.dump(data, f, default_flow_style=False, sort_keys=False)
            logger.info(f"Successfully migrated {base_name} to YAML.")
            return yaml_path
        except ImportError:
            json_path = os.path.join(self.gameplans_dir, f"{base_name}.json")
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            logger.info(f"Successfully migrated {base_name} to JSON.")
            return json_path

    def migrate_all(self, overwrite: bool = False) -> List[str]:
        """Migrate all .ini files in gameplans directory."""
        ini_files = glob.glob(os.path.join(self.gameplans_dir, "*.ini"))
        results = []
        for path in ini_files:
            try:
                out = self.migrate_file(path, overwrite=overwrite)
                results.append(out)
            except Exception as e:
                logger.error(f"Failed to migrate {path}: {e}")
        return results


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    migrator = PlanMigrator()
    migrated = migrator.migrate_all(overwrite=True)
    print(f"\nMigrated {len(migrated)} gameplans to normalized YAML.")


if __name__ == "__main__":
    main()
