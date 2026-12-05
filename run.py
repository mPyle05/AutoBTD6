#!/usr/bin/env python3
"""
AutoBTD6 - Modern CLI Entry Point.
Run automated collection event grinding, single-map farming, live plan recording, or migration.
"""

import sys
import argparse
import logging

from autobtd6.config import Config
from autobtd6.core.state import ExecutionMode
from autobtd6.tools.migrator import PlanMigrator


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%H:%M:%S",
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    logging.root.handlers = [handler]
    logging.root.setLevel(level)


def main():
    parser = argparse.ArgumentParser(
        description="AutoBTD6 - Bloons TD 6 Automation & Collection Event Grinder"
    )
    parser.add_argument(
        "--mode",
        choices=["collection", "single", "fishing", "record", "migrate"],
        default="collection",
        help="Bot execution mode (default: collection)",
    )
    parser.add_argument(
        "--map",
        type=str,
        default=None,
        help="Target map for single-map mode or recorder (e.g. dark_castle, ravine)",
    )
    parser.add_argument(
        "--fishing",
        action="store_true",
        help="Shortcut to launch the Legends Fishing Minigame automation",
    )
    parser.add_argument(
        "--calibrate",
        action="store_true",
        help="Interactively calibrate meter/button regions (used with --mode fishing)",
    )
    parser.add_argument(
        "--patterns",
        action="store_true",
        help="Show learned fish patterns summary and exit",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="Shortcut to launch the Zero-Alt-Tab Live Gameplan Recorder",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Migrate all legacy .ini gameplans to normalized .yaml",
    )
    parser.add_argument(
        "--test-vision",
        action="store_true",
        help="Run live vision and OCR diagnostic test",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose debug logging",
    )

    args = parser.parse_args()
    setup_logging(args.verbose)

    # Shortcut: --test-vision
    if args.test_vision:
        from autobtd6.tools.test_vision import run_vision_test
        run_vision_test()
        return

    # Shortcut: --migrate
    if args.migrate:
        print("Migrating legacy gameplans...")
        migrator = PlanMigrator()
        migrated = migrator.migrate_all(overwrite=True)
        print(f"Migration complete: {len(migrated)} files converted to YAML.")
        return

    # Shortcut: --patterns
    if args.patterns:
        from autobtd6.game.fishing import FishingBot
        FishingBot().print_patterns_summary()
        return

    # Shortcut: --fishing or mode fishing
    if args.fishing or args.mode == "fishing":
        from autobtd6.game.fishing import FishingBot
        bot = FishingBot()
        if args.calibrate:
            bot.run_interactive_calibration()
            return
        print("======================================================")
        print("           AutoBTD6 Fishing Bot Starting...           ")
        print(f"  Patterns:   {len(bot.pattern_library.patterns)} learned in {bot.profile.patterns_dir}/")
        print("  Controls:   F9 = Pause/Resume | F12 = Emergency Stop")
        print("======================================================")
        bot.run()
        return

    # Shortcut: --record or mode record
    if args.record or args.mode == "record":
        from autobtd6.tools.recorder import LiveRecorder
        map_name = args.map or input("Enter map name to record (e.g. dark_castle): ").strip() or "custom_map"
        recorder = LiveRecorder(map_name=map_name)
        recorder.run()
        return

    # Engine execution
    from autobtd6.core.engine import GameEngine
    exec_mode = ExecutionMode.COLLECTION_EVENT if args.mode == "collection" else ExecutionMode.SINGLE_MAP
    target_map = args.map

    if exec_mode == ExecutionMode.SINGLE_MAP and not target_map:
        target_map = "dark_castle"
        print(f"No --map specified for single mode, defaulting to '{target_map}'.")

    config = Config()
    engine = GameEngine(
        config=config,
        mode=exec_mode,
        target_map=target_map,
    )

    print("======================================================")
    print("                 AutoBTD6 Starting...                 ")
    print(f"  Mode:       {exec_mode.value.upper()}")
    if target_map:
        print(f"  Target Map: {target_map}")
    print("  Controls:   F9 = Pause/Resume | F12 = Emergency Stop")
    print("======================================================")

    engine.start()


if __name__ == "__main__":
    main()
