"""
Main orchestrator and state machine for AutoBTD6.
"""

import os
import time
import logging
from typing import Optional, Set

from autobtd6.config import Config
from autobtd6.core.state import GameState, ExecutionMode
from autobtd6.core.window import WindowManager
from autobtd6.core.coords import CoordinateMapper
from autobtd6.core.hotkeys import HotkeyListener
from autobtd6.vision.matcher import VisionMatcher
from autobtd6.vision.ocr import RoundReader
from autobtd6.game.input_controller import InputController
from autobtd6.game.tower import TowerManager
from autobtd6.game.navigator import MapNavigator
from autobtd6.game.collection import CollectionManager
from autobtd6.game.plan import PlanLoader, GamePlan, ActionType

logger = logging.getLogger("AutoBTD6.Engine")


class GameEngine:
    def __init__(
        self,
        config: Optional[Config] = None,
        mode: ExecutionMode = ExecutionMode.COLLECTION_EVENT,
        target_map: Optional[str] = None,
        gameplans_dir: str = "gameplans",
    ):
        self.config = config or Config()
        self.mode = mode
        self.target_map = target_map
        self.gameplans_dir = gameplans_dir

        self.window_mgr = WindowManager()
        self.coord_mapper = CoordinateMapper(base_resolution=self.config.base_resolution)
        self.input_ctrl = InputController(
            default_hold_time=self.config.key_hold_delay,
            default_click_delay=self.config.click_delay,
        )
        self.vision = VisionMatcher(self.coord_mapper, self.window_mgr)
        self.ocr = RoundReader(self.coord_mapper, self.config)
        self.tower_mgr = TowerManager(self.coord_mapper, self.vision, self.input_ctrl, self.config)
        self.navigator = MapNavigator(self.coord_mapper, self.vision, self.input_ctrl, self.config)
        self.collection_mgr = CollectionManager(
            self.coord_mapper, self.vision, self.input_ctrl, self.config, self.navigator
        )
        self.plan_loader = PlanLoader(self.coord_mapper)

        self.state = GameState.HOME
        self.current_map: Optional[str] = None
        self.active_plan: Optional[GamePlan] = None
        self.completed_rounds: Set[int] = set()

        self._is_paused = False
        self._is_running = False
        self.hotkeys = HotkeyListener(
            on_pause_toggle=self.toggle_pause,
            on_stop=self.stop,
        )

    def toggle_pause(self) -> None:
        self._is_paused = not self._is_paused
        status = "PAUSED" if self._is_paused else "RESUMED"
        logger.info(f"== BOT {status} by user (F9) ==")

    def stop(self) -> None:
        logger.info("== EMERGENCY STOP TRIGGERED by user (F12) ==")
        self._is_running = False
        self.state = GameState.STOPPED

    def sync_window_dimensions(self) -> None:
        rect = self.window_mgr.get_client_rect()
        self.coord_mapper.update_client_rect(rect)

    def detect_current_state(self) -> GameState:
        """Inspect visual cues to determine current game screen with confidence scoring."""
        # 1. Check in-game upgrades panel first
        _, score_game, _ = self.vision.find_with_score("img/upgrades.png", threshold=0.72)
        if score_game >= 0.75:
            return GameState.IN_GAME

        # 2. Check Map Selection screen (expert tab or back button)
        _, score_expert, _ = self.vision.find_with_score("img/expert.png", threshold=0.70)
        _, score_back, _ = self.vision.find_with_score("img/back.png", threshold=0.70)
        score_map = max(score_expert, score_back)

        # 3. Check Home screen play button (real home screen matches at 1.000, so require threshold 0.82)
        _, score_home, _ = self.vision.find_with_score("img/play.png", threshold=0.82)

        # 4. Check Collection / Level-up
        _, score_collect, _ = self.vision.find_with_score("img/collect.png", threshold=0.75)
        _, score_lvl, _ = self.vision.find_with_score("img/level_up.png", threshold=0.75)

        candidates = [
            (score_map, GameState.MAP_SELECTION),
            (score_home, GameState.HOME),
            (score_game, GameState.IN_GAME),
            (score_collect, GameState.COLLECTION_REWARD),
            (score_lvl, GameState.VETERAN_LEVEL_UP),
        ]
        candidates.sort(key=lambda x: x[0], reverse=True)
        best_score, best_state = candidates[0]

        logger.debug(
            f"State scores: HOME={score_home:.2f}, MAP={score_map:.2f} (exp={score_expert:.2f}, back={score_back:.2f}), GAME={score_game:.2f} -> Best: {best_state.name} ({best_score:.2f})"
        )

        if best_score >= 0.70:
            return best_state

        return GameState.UNKNOWN

    def load_gameplan(self, map_name: str) -> Optional[GamePlan]:
        """Look for .yaml or .ini gameplan."""
        candidates = [
            os.path.join(self.gameplans_dir, f"{map_name}.yaml"),
            os.path.join(self.gameplans_dir, f"{map_name}.yml"),
            os.path.join(self.gameplans_dir, f"{map_name}.json"),
            os.path.join(self.gameplans_dir, f"{map_name}.ini"),
        ]
        for path in candidates:
            if os.path.exists(path):
                logger.info(f"Loading gameplan from: {path}")
                return self.plan_loader.load(path)

        logger.error(f"No gameplan found for map '{map_name}' in {self.gameplans_dir}")
        return None

    def run_gameplay_loop(self) -> bool:
        """In-game loop: processes round changes and executes actions."""
        logger.info(f"Starting gameplay loop for map: {self.current_map}")
        self.completed_rounds.clear()

        last_round = None
        stall_count = 0

        while self._is_running:
            if self._is_paused:
                time.sleep(0.3)
                continue

            self.sync_window_dimensions()

            # 1. Check for popups, level-ups, victory, defeat
            self.navigator.check_level_up()

            if self.navigator.check_victory():
                logger.info("Game concluded: VICTORY")
                self.state = GameState.HOME
                return True

            if self.navigator.check_defeat():
                logger.warning("Game concluded: DEFEAT")
                self.state = GameState.HOME
                return False

            # 2. Read round number via OCR
            round_num = self.ocr.get_current_round()
            if round_num is None:
                time.sleep(0.2)
                continue

            if round_num != last_round:
                logger.info(f"--- Round {round_num} Active ---")
                last_round = round_num
                stall_count = 0

            # 3. Check for planned actions for this round
            if self.active_plan and round_num not in self.completed_rounds:
                actions = self.active_plan.get_actions_for_round(round_num)
                if actions:
                    logger.info(f"[Round {round_num}] Executing {len(actions)} actions...")
                    for act in actions:
                        if not self._is_running or self._is_paused:
                            break

                        if act.action_type == ActionType.PLACE and act.pos and act.tower:
                            self.tower_mgr.place(act.pos[0], act.pos[1], act.tower)
                            time.sleep(0.2)

                        elif act.action_type == ActionType.UPGRADE and act.pos and act.paths:
                            self.tower_mgr.upgrade(act.pos[0], act.pos[1], act.paths)
                            time.sleep(0.2)

                        elif act.action_type == ActionType.SELL and act.pos:
                            self.tower_mgr.sell(act.pos[0], act.pos[1])
                            time.sleep(0.15)

                        elif act.action_type == ActionType.REMOVE and act.pos:
                            self.tower_mgr.remove_obstacle(act.pos[0], act.pos[1])
                            time.sleep(0.2)

                        elif act.action_type == ActionType.START:
                            # Press space twice to trigger and fast-forward
                            self.input_ctrl.send_key("space", hold_time=0.04)
                            time.sleep(0.2)
                            self.input_ctrl.send_key("space", hold_time=0.04)
                            time.sleep(0.2)

                self.completed_rounds.add(round_num)

            time.sleep(0.15)

        return False

    def start(self) -> None:
        """Main engine execution entry point."""
        if self.mode == ExecutionMode.FISHING:
            from autobtd6.game.fishing import FishingBot
            bot = FishingBot(window_mgr=self.window_mgr, coord_mapper=self.coord_mapper)
            bot.run()
            return

        logger.info("Starting AutoBTD6 Engine...")
        self._is_running = True
        self.hotkeys.start()

        # Try to locate and focus BTD6 window
        if self.window_mgr.find_window():
            logger.info("BloonsTD6 window located! Focusing...")
            self.window_mgr.focus()
            time.sleep(0.5)
            self.sync_window_dimensions()
        else:
            logger.warning("BloonsTD6 window not found. Using full display reference.")

        try:
            while self._is_running:
                if self._is_paused:
                    time.sleep(0.3)
                    continue

                self.sync_window_dimensions()
                detected = self.detect_current_state()
                logger.info(f"Detected game state: {detected.name}")

                if detected != GameState.UNKNOWN:
                    self.state = detected

                logger.debug(f"State: {self.state.name} | Map: {self.current_map}")

                if self.state == GameState.HOME:
                    logger.info("Clicking Play button...")
                    self.vision.click("img/play.png", timeout=2.0)
                    time.sleep(1.2)  # Allow slide transition animation to complete
                    self.state = GameState.MAP_SELECTION

                elif self.state == GameState.COLLECTION_REWARD:
                    self.collection_mgr.claim_rewards()
                    self.state = GameState.HOME

                elif self.state == GameState.MAP_SELECTION:
                    target = None
                    if self.mode == ExecutionMode.COLLECTION_EVENT:
                        target = self.collection_mgr.find_bonus_map()
                        if not target:
                            logger.info("Falling back to default expert map: dark_castle")
                            target = "dark_castle"
                    else:
                        target = self.target_map or "dark_castle"

                    self.current_map = target
                    self.active_plan = self.load_gameplan(target)

                    if not self.active_plan:
                        logger.error(f"Cannot proceed without gameplan for '{target}'. Exiting.")
                        break

                    difficulty = self.active_plan.difficulty
                    mode = self.active_plan.mode
                    self.navigator.start_game(target, difficulty=difficulty, mode=mode)
                    self.state = GameState.IN_GAME

                elif self.state == GameState.IN_GAME:
                    self.run_gameplay_loop()

                elif self.state == GameState.VETERAN_LEVEL_UP:
                    self.navigator.check_level_up()

                time.sleep(0.2)

        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received.")
        finally:
            self.hotkeys.stop()
            logger.info("AutoBTD6 Engine shut down cleanly.")
