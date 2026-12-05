"""
Map navigation, mode selection, and victory/defeat handling for AutoBTD6.
Normalized across any display resolution.
"""

import time
import logging
from typing import Optional, Tuple

from autobtd6.core.coords import CoordinateMapper
from autobtd6.config import Config
from autobtd6.vision.matcher import VisionMatcher
from autobtd6.game.input_controller import InputController

logger = logging.getLogger("AutoBTD6.Navigator")


class MapNavigator:
    # Normalized reference coordinates for map selection screen
    ADVANCED_NORM = (1836 / 3200, 1817 / 2000)
    EXPERT_NORM = (2300 / 3200, 1831 / 2000)
    MAP_START_NORM = (810 / 3200, 487 / 2000)
    MAP_OFFSET_NORM = (800 / 3200, 600 / 2000)

    # Normalized difficulty buttons
    EASY_NORM = (984 / 3200, 900 / 2000)
    MED_NORM = (1621 / 3200, 900 / 2000)
    HARD_NORM = (2224 / 3200, 900 / 2000)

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

    def start_game(
        self,
        map_name: str,
        difficulty: str = "hard",
        mode: str = "impoppable",
    ) -> bool:
        """Navigate menus and launch the specified map and mode."""
        if map_name not in self.config.maps:
            logger.error(f"Map '{map_name}' not defined in map configuration.")
            return False

        page_num, map_index = self.config.maps[map_name]
        logger.info(f"Navigating to map '{map_name}' (page {page_num}, slot {map_index})...")

        # Select Expert category with settling delays
        adv_pos = self.coord_mapper.norm_to_screen(*self.ADVANCED_NORM)
        exp_pos = self.coord_mapper.norm_to_screen(*self.EXPERT_NORM)

        self.input.click(adv_pos, delay=0.35)
        self.input.click(exp_pos, delay=0.35)

        # Page turn if needed
        for _ in range(page_num - 1):
            self.input.click(exp_pos, delay=0.35)

        # Calculate map grid position (2 rows x 3 columns)
        start_x, start_y = self.MAP_START_NORM
        off_x, off_y = self.MAP_OFFSET_NORM

        if map_index < 4:
            nx = start_x + (off_x * (map_index - 1))
            ny = start_y
        else:
            nx = start_x + (off_x * (map_index - 4))
            ny = start_y + off_y

        map_click_pos = self.coord_mapper.norm_to_screen(nx, ny)
        self.input.click(map_click_pos, delay=0.6)

        # Select difficulty
        diff_lower = difficulty.lower()
        diff_coords = {
            "easy": self.EASY_NORM,
            "medium": self.MED_NORM,
            "hard": self.HARD_NORM,
        }
        if not self.vision.click(f"modes/{diff_lower}.png", timeout=1.8, confidence=0.65):
            if diff_lower in diff_coords:
                logger.info(f"Using fallback coordinate for difficulty '{diff_lower}'...")
                self.input.click(self.coord_mapper.norm_to_screen(*diff_coords[diff_lower]), delay=0.4)

        time.sleep(0.8)  # Allow sub-mode cards to animate onto screen

        # Select sub-mode
        mode_lower = mode.lower()
        submode_coords = {
            "standard": (984 / 3200, 800 / 2000),
            "magic": (1621 / 3200, 800 / 2000),
            "double_hp": (2224 / 3200, 800 / 2000),
            "half_cash": (984 / 3200, 1350 / 2000),
            "abr": (1621 / 3200, 1350 / 2000),
            "impoppable": (2224 / 3200, 1350 / 2000),
            "chimps": (2224 / 3200, 1350 / 2000),
        }
        submode_clicked = self.vision.click(f"modes/{mode_lower}.png", timeout=2.5, confidence=0.60)
        if not submode_clicked:
            if mode_lower in submode_coords:
                logger.info(f"Using fallback coordinate for sub-mode '{mode_lower}'...")
                self.input.click(self.coord_mapper.norm_to_screen(*submode_coords[mode_lower]), delay=0.5)
                submode_clicked = True
            else:
                logger.warning(f"Could not find template modes/{mode_lower}.png")

        if submode_clicked:
            time.sleep(0.5)
            # Confirm overwrite prompt ONLY if dialog appears, strictly in center modal area
            self.vision.click(
                "modes/ok.png",
                timeout=1.5,
                confidence=0.80,
                roi=(0.40, 0.40, 0.35, 0.35),
                is_norm_roi=True,
            )

        # Wait up to 10 seconds for map to load (indicated by upgrades panel)
        logger.info("Waiting for game to load into map...")
        start_wait = time.time()
        while time.time() - start_wait < 10.0:
            if self.vision.find("img/upgrades.png", threshold=0.72):
                logger.info(f"Map '{map_name}' successfully loaded!")
                return True
            time.sleep(0.5)

        return True

    def check_victory(self) -> bool:
        """Check for victory screen and navigate back home."""
        if self.vision.find("img/insta.png"):
            self.vision.click("img/insta.png", timeout=2.0)
            time.sleep(0.4)

        if self.vision.find("img/victory.png"):
            logger.info("Victory screen detected!")
            self.vision.click("img/next.png", timeout=3.0)
            self.vision.click("img/home.png", timeout=3.0)
            return True
        return False

    def check_defeat(self) -> bool:
        """Check for defeat screen and return home."""
        if self.vision.find("img/defeat.png"):
            logger.warning("Defeat screen detected!")
            self.vision.click("img/home.png", timeout=3.0)
            return True
        return False

    def check_level_up(self) -> bool:
        """Dismiss level up notifications."""
        if self.vision.find("img/level_up.png"):
            logger.info("Level-up notification detected, dismissing...")
            self.vision.click("img/level_up.png", timeout=2.0)
            return True
        return False
