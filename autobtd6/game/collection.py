"""
Collection event bonus detector and crate reward claimer.
"""

import time
import logging
from typing import Optional, Tuple

from autobtd6.core.coords import CoordinateMapper
from autobtd6.config import Config
from autobtd6.vision.matcher import VisionMatcher
from autobtd6.game.input_controller import InputController
from autobtd6.game.navigator import MapNavigator

logger = logging.getLogger("AutoBTD6.Collection")


class CollectionManager:
    def __init__(
        self,
        coord_mapper: CoordinateMapper,
        vision: VisionMatcher,
        input_ctrl: InputController,
        config: Config,
        navigator: MapNavigator,
    ):
        self.coord_mapper = coord_mapper
        self.vision = vision
        self.input = input_ctrl
        self.config = config
        self.navigator = navigator

    def find_bonus_map(self, event_icon_name: str = "july4th") -> Optional[str]:
        """
        Scan Expert maps across pages to find which map holds the collection event bonus token.
        :param event_icon_name: Template name in img/ (e.g. 'july4th' or 'collect')
        :return: map_name or None
        """
        template_path = f"img/{event_icon_name}.png"
        adv_pos = self.coord_mapper.norm_to_screen(*MapNavigator.ADVANCED_NORM)
        exp_pos = self.coord_mapper.norm_to_screen(*MapNavigator.EXPERT_NORM)

        # Go to Page 1
        self.input.click(adv_pos, delay=0.15)
        self.input.click(exp_pos, delay=0.2)

        page_num = 1
        match_loc = self.vision.find(template_path, threshold=0.72)

        # Check Page 2 if not on Page 1
        if not match_loc:
            self.input.click(exp_pos, delay=0.2)
            page_num = 2
            match_loc = self.vision.find(template_path, threshold=0.72)

        if not match_loc:
            logger.warning("No bonus map detected with current event icon.")
            return None

        # Convert screen match_loc to normalized
        norm_x, norm_y = self.coord_mapper.screen_to_norm(*match_loc)
        start_x, start_y = MapNavigator.MAP_START_NORM
        off_x, off_y = MapNavigator.MAP_OFFSET_NORM

        col = round((norm_x - start_x) / off_x) + 1
        row = round((norm_y - start_y) / off_y) + 1
        col = max(1, min(3, col))
        row = max(1, min(2, row))

        slot_num = col + (row - 1) * 3
        target_coords = (page_num, slot_num)

        for name, coords in self.config.maps.items():
            if coords == target_coords:
                logger.info(f"Detected event bonus on map '{name}' (page {page_num}, slot {slot_num})")
                return name

        logger.warning(f"Found event token at page {page_num}, slot {slot_num}, but no matching map defined.")
        return None

    def claim_rewards(self) -> bool:
        """Process collection event rewards, opening crates and returning home."""
        logger.info("Opening collection event reward screen...")
        self.vision.click("img/collect.png", timeout=3.0)

        deadline = time.time() + 45.0
        while time.time() < deadline:
            if self.vision.find("img/lowestTier.png"):
                self.vision.click("img/lowestTier.png", delay=0.3)
            if self.vision.find("img/midTier.png"):
                self.vision.click("img/midTier.png", delay=0.3)
            if self.vision.find("img/insta.png"):
                self.vision.click("img/insta.png", delay=0.3)
            if self.vision.find("img/continue.png"):
                self.vision.click("img/continue.png", delay=0.3)
            if self.vision.find("img/back.png"):
                self.vision.click("img/back.png", delay=0.3)
                logger.info("Collection rewards claimed successfully.")
                return True
            time.sleep(0.2)

        logger.warning("Timed out while claiming collection rewards.")
        return False
