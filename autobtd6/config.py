"""
Configuration manager for AutoBTD6.
Loads config.ini with sensible defaults.
"""

import os
import configparser
from typing import Dict, Any, Optional

DEFAULT_HOTKEYS = {
    # Primary
    "dart": "q",
    "boomer": "w",
    "bomb": "e",
    "tack": "r",
    "ice": "t",
    "glue": "y",
    "desperado": "o",
    # Military
    "sniper": "z",
    "sub": "x",
    "boat": "c",
    "ace": "v",
    "heli": "b",
    "mortar": "n",
    "dartling": "m",
    # Magic
    "wizard": "a",
    "super": "s",
    "ninja": "d",
    "alch": "f",
    "druid": "g",
    "mermonkey": "p",
    # Support
    "farm": "h",
    "spike": "j",
    "village": "k",
    "engineer": "l",
    "beast": "i",
    # Hero
    "hero": "u",
    # Upgrades
    "upgrade_top": ",",
    "upgrade_mid": ".",
    "upgrade_bot": "/",
    # Controls
    "play": "space",
    "cancel": "escape",
    "sell": "backspace",
}

DEFAULT_MAPS = {
    "glacial_trail": (1, 1),
    "dark_dungeons": (1, 2),
    "sanctuary": (1, 3),
    "ravine": (1, 4),
    "flooded_valley": (1, 5),
    "infernal": (1, 6),
    "bloody_puddles": (2, 1),
    "workshop": (2, 2),
    "quad": (2, 3),
    "dark_castle": (2, 4),
    "muddy_puddles": (2, 5),
    "ouch": (2, 6),
}


class Config:
    def __init__(self, config_path: str = "config.ini"):
        self.config_path = config_path
        self.parser = configparser.ConfigParser()
        self.hotkeys: Dict[str, str] = dict(DEFAULT_HOTKEYS)
        self.maps: Dict[str, tuple[int, int]] = dict(DEFAULT_MAPS)
        self.base_resolution = (3200, 2000)
        self.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        self.hero_norm_pos = (2900 / 3200, 478 / 2000)
        self.round_region_norm = (2240 / 3200, 135 / 2000, 335 / 3200, 75 / 2000)
        self.selected_region_norm = (2557 / 3200, 213 / 2000, 200 / 3200, 150 / 2000)

        # Delays and timeouts
        self.key_hold_delay = 0.06
        self.click_delay = 0.15
        self.placement_timeout = 1.5
        self.placement_retries = 3

        self.load()

    def load(self) -> None:
        if os.path.exists(self.config_path):
            self.parser.read(self.config_path)

            if "Hotkeys" in self.parser:
                for k, v in self.parser["Hotkeys"].items():
                    self.hotkeys[k.strip().lower()] = v.strip().lower()

            if "Map" in self.parser:
                for k, v in self.parser["Map"].items():
                    parts = [int(p.strip()) for p in v.split(",") if p.strip()]
                    if len(parts) == 2:
                        self.maps[k.strip().lower()] = (parts[0], parts[1])

            if "Settings" in self.parser:
                settings = self.parser["Settings"]
                if "tesseract_cmd" in settings:
                    self.tesseract_cmd = settings["tesseract_cmd"].strip()
                if "placement_timeout" in settings:
                    self.placement_timeout = float(settings["placement_timeout"])
                if "placement_retries" in settings:
                    self.placement_retries = int(settings["placement_retries"])

    def get_hotkey(self, tower_or_action: str) -> Optional[str]:
        return self.hotkeys.get(tower_or_action.lower())
