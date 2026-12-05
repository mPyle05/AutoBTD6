"""
Verified tower placement and upgrade state machine for AutoBTD6.
Recovers gracefully from micro-stutters and game lag.
"""

import time
import logging
from typing import Tuple, List, Optional

from autobtd6.core.coords import CoordinateMapper
from autobtd6.config import Config
from autobtd6.vision.matcher import VisionMatcher
from autobtd6.game.input_controller import InputController

logger = logging.getLogger("AutoBTD6.Tower")


class TowerManager:
    def __init__(
        self,
        coord_mapper: CoordinateMapper,
        vision: VisionMatcher,
        input_ctrl: InputController,
        config: Config,
    ):
        self.coord_mapper = coord_mapper
        self.vision = vision
        self.input = input_ctrl
        self.config = config

    def is_placement_active(self) -> bool:
        """Check if tower placement mode is active (cancel/close button visible)."""
        return self.vision.find(
            "img/close.png",
            threshold=0.75,
            roi=self.config.selected_region_norm,
            is_norm_roi=True,
        ) is not None

    def is_tower_selected(self) -> bool:
        """Check if an existing placed tower is currently selected (sell button visible)."""
        return self.vision.find(
            "img/sell.png",
            threshold=0.75,
            roi=self.config.selected_region_norm,
            is_norm_roi=True,
        ) is not None

    def wait_for_placement_state(self, active: bool, timeout: float = 1.5) -> bool:
        """Poll until placement state matches expected active status."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_placement_active() == active:
                return True
            time.sleep(0.04)
        return False

    def wait_for_selection_state(self, active: bool, timeout: float = 1.5) -> bool:
        """Poll until tower selection state matches expected active status."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_tower_selected() == active:
                return True
            time.sleep(0.04)
        return False

    def place(
        self,
        norm_x: float,
        norm_y: float,
        tower_name: str,
        retries: Optional[int] = None,
    ) -> bool:
        """
        Robustly place a tower with lag verification and auto-retry.
        :param norm_x: Normalized X coordinate (0.0 - 1.0)
        :param norm_y: Normalized Y coordinate (0.0 - 1.0)
        :param tower_name: Name of tower (e.g., 'ninja', 'alch', 'hero')
        :param retries: Number of retry attempts on lag/failure
        :return: True if placement confirmed, False otherwise
        """
        max_attempts = retries if retries is not None else self.config.placement_retries
        target_screen_pos = self.coord_mapper.norm_to_screen(norm_x, norm_y)
        hotkey = self.config.get_hotkey(tower_name)

        if tower_name != "hero" and not hotkey:
            logger.error(f"No hotkey configured for tower: '{tower_name}'")
            return False

        for attempt in range(1, max_attempts + 1):
            # 1. Clear any lingering selection or menus
            self.input.send_key("escape", hold_time=0.04)
            time.sleep(0.06)

            # 2. Trigger placement hotkey or hero click
            if tower_name == "hero":
                hero_pos = self.coord_mapper.norm_to_screen(*self.config.hero_norm_pos)
                self.input.click(hero_pos, delay=0.1)
            else:
                self.input.send_key(hotkey, hold_time=self.config.key_hold_delay)

            # 3. Wait for placement preview UI to activate
            if not self.wait_for_placement_state(active=True, timeout=self.config.placement_timeout):
                logger.warning(
                    f"[Lag] Placement preview for '{tower_name}' did not appear (attempt {attempt}/{max_attempts})"
                )
                continue

            # 4. Click at target placement location
            self.input.click(target_screen_pos, delay=0.1)

            # 5. Confirm placement completed (cancel button should disappear)
            if self.wait_for_placement_state(active=False, timeout=1.0):
                logger.info(f"Successfully placed {tower_name} at ({norm_x:.3f}, {norm_y:.3f})")
                return True

            logger.warning(
                f"[Failed] Placement click was rejected or lagged at ({norm_x:.3f}, {norm_y:.3f}) (attempt {attempt}/{max_attempts})"
            )

        # Cleanup on failure
        self.input.send_key("escape")
        logger.error(f"Permanently failed to place {tower_name} at ({norm_x:.3f}, {norm_y:.3f}) after {max_attempts} attempts.")
        return False

    def upgrade(
        self,
        norm_x: float,
        norm_y: float,
        paths: List[int],
        retries: int = 2,
    ) -> bool:
        """
        Select tower and apply path upgrades.
        :param norm_x: Normalized X position of tower
        :param norm_y: Normalized Y position of tower
        :param paths: [top_path_times, mid_path_times, bot_path_times] e.g. [2, 0, 4]
        :return: True if upgrades applied
        """
        target_pos = self.coord_mapper.norm_to_screen(norm_x, norm_y)
        path_keys = [
            self.config.get_hotkey("upgrade_top") or ",",
            self.config.get_hotkey("upgrade_mid") or ".",
            self.config.get_hotkey("upgrade_bot") or "/",
        ]

        for attempt in range(1, retries + 1):
            # Select the tower
            self.input.click(target_pos, delay=0.15)

            if not self.wait_for_selection_state(active=True, timeout=1.0):
                logger.warning(
                    f"Could not select tower at ({norm_x:.3f}, {norm_y:.3f}) (attempt {attempt}/{retries})"
                )
                self.input.send_key("escape")
                time.sleep(0.1)
                continue

            # Apply upgrades
            for path_idx, count in enumerate(paths):
                key = path_keys[path_idx]
                for _ in range(count):
                    self.input.send_key(key, hold_time=0.05)
                    time.sleep(0.15)

            # Deselect
            self.input.send_key("escape", hold_time=0.04)
            time.sleep(0.08)
            return True

        self.input.send_key("escape")
        logger.error(f"Failed to upgrade tower at ({norm_x:.3f}, {norm_y:.3f})")
        return False

    def sell(self, norm_x: float, norm_y: float) -> bool:
        """Sell tower at coordinate."""
        target_pos = self.coord_mapper.norm_to_screen(norm_x, norm_y)
        sell_key = self.config.get_hotkey("sell") or "backspace"

        for _ in range(3):
            self.input.click(target_pos, delay=0.15)
            if self.wait_for_selection_state(active=True, timeout=0.8):
                self.input.send_key(sell_key, hold_time=0.06)
                time.sleep(0.1)
                self.input.send_key("escape")
                return True
        return False

    def remove_obstacle(self, norm_x: float, norm_y: float) -> bool:
        """Click obstacle and confirm removal."""
        target_pos = self.coord_mapper.norm_to_screen(norm_x, norm_y)
        self.input.click(target_pos, delay=0.2)
        return self.vision.click("img/remove.png", timeout=2.0)
