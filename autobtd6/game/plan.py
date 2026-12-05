"""
Gameplan parser and execution engine for AutoBTD6.
Supports both legacy .ini and modern .yaml / .json gameplans with normalized coordinates.
"""

import os
import re
import json
import logging
import configparser
from typing import List, Dict, Tuple, Optional, Any, Union

from autobtd6.core.coords import CoordinateMapper

logger = logging.getLogger("AutoBTD6.Plan")


class ActionType:
    PLACE = "place"
    UPGRADE = "upgrade"
    SELL = "sell"
    REMOVE = "remove"
    START = "start"
    ABILITY = "ability"
    TARGET = "target"


class GameAction:
    def __init__(
        self,
        action_type: str,
        tower: Optional[str] = None,
        pos: Optional[Tuple[float, float]] = None,
        paths: Optional[List[int]] = None,
        target_mode: Optional[str] = None,
        raw_data: Optional[Dict[str, Any]] = None,
    ):
        self.action_type = action_type
        self.tower = tower
        self.pos = pos  # Normalized (nx, ny)
        self.paths = paths  # [top, mid, bot]
        self.target_mode = target_mode
        self.raw_data = raw_data or {}

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"action": self.action_type}
        if self.tower:
            d["tower"] = self.tower
        if self.pos:
            d["pos"] = [round(self.pos[0], 4), round(self.pos[1], 4)]
        if self.paths:
            d["paths"] = self.paths
        if self.target_mode:
            d["target"] = self.target_mode
        return d

    def __repr__(self) -> str:
        return f"GameAction({self.action_type}, tower={self.tower}, pos={self.pos}, paths={self.paths})"


class GamePlan:
    def __init__(
        self,
        map_name: str = "",
        difficulty: str = "hard",
        mode: str = "impoppable",
    ):
        self.map_name = map_name
        self.difficulty = difficulty
        self.mode = mode
        # Map of round_id (int or range str) to list of GameAction
        self.rounds: Dict[Union[int, str], List[GameAction]] = {}

    def add_action(self, round_key: Union[int, str], action: GameAction) -> None:
        if round_key not in self.rounds:
            self.rounds[round_key] = []
        self.rounds[round_key].append(action)

    def get_actions_for_round(self, current_round: int) -> List[GameAction]:
        """Find all actions registered for current round (exact or range)."""
        matched_actions = []
        for section, actions in self.rounds.items():
            if isinstance(section, int):
                if section == current_round:
                    matched_actions.extend(actions)
            elif isinstance(section, str):
                if section.isdigit() and int(section) == current_round:
                    matched_actions.extend(actions)
                elif "-" in section:
                    try:
                        start, end = map(int, section.split("-"))
                        if start <= current_round <= end:
                            matched_actions.extend(actions)
                    except ValueError:
                        pass
        return matched_actions


class PlanLoader:
    def __init__(self, coord_mapper: Optional[CoordinateMapper] = None):
        self.coord_mapper = coord_mapper or CoordinateMapper()

    def load(self, file_path: str) -> GamePlan:
        """Load either .ini or .yaml/.json gameplan."""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Gameplan file not found: {file_path}")

        ext = os.path.splitext(file_path)[1].lower()
        if ext in (".yaml", ".yml"):
            return self._load_yaml(file_path)
        elif ext == ".json":
            return self._load_json(file_path)
        elif ext == ".ini":
            return self._load_ini(file_path)
        else:
            raise ValueError(f"Unsupported gameplan format: {ext}")

    def _parse_upgrade_str(self, s: str) -> List[int]:
        s = s.strip()
        if len(s) >= 3 and s[:3].isdigit():
            return [int(s[0]), int(s[1]), int(s[2])]
        return [0, 0, 0]

    def _load_ini(self, file_path: str) -> GamePlan:
        parser = configparser.ConfigParser()
        parser.read(file_path)

        base_name = os.path.splitext(os.path.basename(file_path))[0]
        plan = GamePlan(map_name=base_name)

        for section in parser.sections():
            actions_dict = dict(parser[section])
            sec_key: Union[int, str] = int(section) if section.isdigit() else section

            # Collect all place keys sorted by index
            place_keys = sorted(
                [k for k in actions_dict if k.startswith("place")],
                key=lambda k: int(re.findall(r"\d+", k)[0]) if re.findall(r"\d+", k) else 99,
            )
            upgrade_keys = sorted(
                [k for k in actions_dict if k.startswith("upgrade")],
                key=lambda k: int(re.findall(r"\d+", k)[0]) if re.findall(r"\d+", k) else 99,
            )

            # Process placements
            for pk in place_keys:
                val = actions_dict[pk]
                parts = [p.strip() for p in val.split(",")]
                if len(parts) >= 3:
                    tower_name = parts[0]
                    raw_x, raw_y = float(parts[1]), float(parts[2])
                    # If coordinates are > 1.0, they are legacy 3200x2000 pixels
                    if raw_x > 1.0 or raw_y > 1.0:
                        norm_pos = self.coord_mapper.legacy_to_norm(raw_x, raw_y)
                    else:
                        norm_pos = (raw_x, raw_y)

                    plan.add_action(
                        sec_key,
                        GameAction(action_type=ActionType.PLACE, tower=tower_name, pos=norm_pos),
                    )

            # Process upgrades
            for uk in upgrade_keys:
                val = actions_dict[uk]
                parts = [p.strip() for p in val.split(",")]
                if len(parts) >= 3:
                    raw_x, raw_y = float(parts[0]), float(parts[1])
                    upgrade_str = parts[2]
                    if raw_x > 1.0 or raw_y > 1.0:
                        norm_pos = self.coord_mapper.legacy_to_norm(raw_x, raw_y)
                    else:
                        norm_pos = (raw_x, raw_y)
                    paths = self._parse_upgrade_str(upgrade_str)

                    plan.add_action(
                        sec_key,
                        GameAction(action_type=ActionType.UPGRADE, pos=norm_pos, paths=paths),
                    )

            # Process start round flag
            if "start" in actions_dict and actions_dict["start"].strip().lower() in ("true", "1"):
                plan.add_action(sec_key, GameAction(action_type=ActionType.START))

        return plan

    def _load_yaml(self, file_path: str) -> GamePlan:
        try:
            import yaml
            with open(file_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except ImportError:
            # Fallback to json if file is valid JSON formatted YAML
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)

        return self._build_plan_from_dict(data, file_path)

    def _load_json(self, file_path: str) -> GamePlan:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return self._build_plan_from_dict(data, file_path)

    def _build_plan_from_dict(self, data: Dict[str, Any], file_path: str) -> GamePlan:
        base_name = data.get("map") or os.path.splitext(os.path.basename(file_path))[0]
        plan = GamePlan(
            map_name=base_name,
            difficulty=data.get("difficulty", "hard"),
            mode=data.get("mode", "impoppable"),
        )

        rounds_dict = data.get("rounds", {})
        for round_key, action_list in rounds_dict.items():
            sec_key: Union[int, str] = int(round_key) if str(round_key).isdigit() else str(round_key)
            for item in action_list:
                act_type = item.get("action", "").lower()
                tower = item.get("tower")
                raw_pos = item.get("pos") or item.get("target")
                norm_pos = None
                if raw_pos and len(raw_pos) == 2:
                    rx, ry = float(raw_pos[0]), float(raw_pos[1])
                    if rx > 1.0 or ry > 1.0:
                        norm_pos = self.coord_mapper.legacy_to_norm(rx, ry)
                    else:
                        norm_pos = (rx, ry)

                paths = item.get("paths")
                if isinstance(paths, str):
                    paths = self._parse_upgrade_str(paths)

                action = GameAction(
                    action_type=act_type,
                    tower=tower,
                    pos=norm_pos,
                    paths=paths,
                    target_mode=item.get("target_mode"),
                    raw_data=item,
                )
                plan.add_action(sec_key, action)

        return plan
