"""
Zero-Alt-Tab Live Gameplan Recorder for AutoBTD6.
Automatically records tower placements, upgrades, and rounds in real time while you play,
with audio confirmation beeps.
"""

import os
import sys
import time
import json
import logging
import threading
from typing import Optional, Dict, List, Any, Tuple

import pyautogui
import keyboard

from autobtd6.config import Config
from autobtd6.core.coords import CoordinateMapper
from autobtd6.core.window import WindowManager
from autobtd6.vision.ocr import RoundReader

logger = logging.getLogger("AutoBTD6.Recorder")


class LiveRecorder:
    def __init__(self, map_name: str = "custom_plan", output_dir: str = "gameplans"):
        self.map_name = map_name
        self.output_dir = output_dir
        self.config = Config()
        self.window_mgr = WindowManager()
        self.coord_mapper = CoordinateMapper(base_resolution=self.config.base_resolution)
        self.ocr = RoundReader(self.coord_mapper, self.config)

        self.current_round: int = 1
        self.pending_tower: Optional[str] = None
        self.last_selected_pos: Optional[Tuple[float, float]] = None

        # Data store: round_num -> list of action dicts
        self.recorded_rounds: Dict[int, List[Dict[str, Any]]] = {}
        self.action_history: List[Tuple[int, Dict[str, Any]]] = []

        self._running = False
        self._reverse_hotkeys: Dict[str, str] = {
            v.lower(): k.lower() for k, v in self.config.hotkeys.items()
        }

    def _beep(self, frequency: int = 1000, duration: int = 100) -> None:
        """Audio feedback confirmation beep."""
        if sys.platform == "win32":
            try:
                import winsound
                winsound.Beep(frequency, duration)
            except Exception:
                pass

    def _ocr_round_worker(self) -> None:
        """Background thread continuously polling current round via OCR."""
        while self._running:
            try:
                rect = self.window_mgr.get_client_rect()
                self.coord_mapper.update_client_rect(rect)
                detected = self.ocr.get_current_round()
                if detected and detected != self.current_round:
                    self.current_round = detected
                    logger.info(f"[Recorder] Detected Round Change -> Round {self.current_round}")
            except Exception as e:
                logger.debug(f"OCR poll error: {e}")
            time.sleep(1.0)

    def _on_key_event(self, e: keyboard.KeyboardEvent) -> None:
        if e.event_type != keyboard.KEY_DOWN:
            return

        key = e.name.lower()

        # Tower hotkeys
        if key in self._reverse_hotkeys:
            tower_candidate = self._reverse_hotkeys[key]
            # Ignore utility keys
            if tower_candidate not in ("upgrade_top", "upgrade_mid", "upgrade_bot", "play", "cancel", "sell"):
                self.pending_tower = tower_candidate
                logger.info(f"[Armed] Tower '{self.pending_tower}' ready. Click map to place.")
                return

        # Upgrades: , . /
        if key in (",", ".", "/"):
            path_idx = {",": 0, ".": 1, "/": 2}[key]
            self._record_upgrade(path_idx)

        # Space (Round start)
        elif key == "space":
            self._record_start_flag()

    def _on_mouse_click(self) -> None:
        """Check for mouse click in game window."""
        pass  # Handled in main listener loop

    def _record_placement(self, nx: float, ny: float) -> None:
        if not self.pending_tower:
            # If no tower was armed, this click is selecting an existing tower
            self.last_selected_pos = (nx, ny)
            return

        action = {
            "action": "place",
            "tower": self.pending_tower,
            "pos": [nx, ny],
        }

        if self.current_round not in self.recorded_rounds:
            self.recorded_rounds[self.current_round] = []

        self.recorded_rounds[self.current_round].append(action)
        self.action_history.append((self.current_round, action))
        self.last_selected_pos = (nx, ny)

        logger.info(
            f"[Recorded Round {self.current_round}] Placed {self.pending_tower} at ({nx:.3f}, {ny:.3f})"
        )
        self._beep(1100, 120)  # High confirmation beep
        self.pending_tower = None

    def _record_upgrade(self, path_index: int) -> None:
        if not self.last_selected_pos:
            logger.warning("No tower selected to upgrade. Click on the tower first.")
            return

        # Check if an upgrade action already exists for this tower in this round
        paths = [0, 0, 0]
        paths[path_index] = 1

        action = {
            "action": "upgrade",
            "target": [self.last_selected_pos[0], self.last_selected_pos[1]],
            "paths": paths,
        }

        if self.current_round not in self.recorded_rounds:
            self.recorded_rounds[self.current_round] = []

        self.recorded_rounds[self.current_round].append(action)
        self.action_history.append((self.current_round, action))

        path_names = ["Top", "Mid", "Bot"]
        logger.info(
            f"[Recorded Round {self.current_round}] Upgrade {path_names[path_index]} on tower at ({self.last_selected_pos[0]:.3f}, {self.last_selected_pos[1]:.3f})"
        )
        self._beep(800, 90)  # Mid confirmation beep

    def _record_start_flag(self) -> None:
        if self.current_round not in self.recorded_rounds:
            self.recorded_rounds[self.current_round] = []

        # Avoid duplicate start flags
        for existing in self.recorded_rounds[self.current_round]:
            if existing.get("action") == "start":
                return

        action = {"action": "start"}
        self.recorded_rounds[self.current_round].append(action)
        logger.info(f"[Recorded Round {self.current_round}] Round Start Flag")

    def undo_last_action(self) -> None:
        """Undo last recorded placement or upgrade."""
        if not self.action_history:
            logger.warning("No actions to undo.")
            return

        rnd, act = self.action_history.pop()
        if rnd in self.recorded_rounds and act in self.recorded_rounds[rnd]:
            self.recorded_rounds[rnd].remove(act)
            if not self.recorded_rounds[rnd]:
                del self.recorded_rounds[rnd]

        logger.info(f"[Undo] Removed action from Round {rnd}: {act}")
        self._beep(400, 200)  # Low undo beep

    def save_plan(self) -> str:
        """Save recorded actions to YAML (or JSON fallback)."""
        os.makedirs(self.output_dir, exist_ok=True)
        data = {
            "map": self.map_name,
            "difficulty": "hard",
            "mode": "impoppable",
            "rounds": self.recorded_rounds,
        }

        yaml_path = os.path.join(self.output_dir, f"{self.map_name}.yaml")
        try:
            import yaml
            with open(yaml_path, "w", encoding="utf-8") as f:
                yaml.dump(data, f, default_flow_style=False, sort_keys=False)
            logger.info(f"== Successfully saved gameplan to {yaml_path} ==")
            self._beep(1500, 300)
            return yaml_path
        except ImportError:
            json_path = os.path.join(self.output_dir, f"{self.map_name}.json")
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            logger.info(f"== Successfully saved gameplan to {json_path} ==")
            self._beep(1500, 300)
            return json_path

    def run(self) -> None:
        """Main recorder loop."""
        print("======================================================")
        print("     AutoBTD6 Zero-Alt-Tab Live Gameplan Recorder    ")
        print("======================================================")
        print(f"Target Map: {self.map_name}")
        print("Controls:")
        print("  - Just play normally in BTD6!")
        print("  - Press tower hotkey (e.g. 'd') + Click map to place.")
        print("  - Click placed tower + press ',', '.', '/' to upgrade.")
        print("  - F8 : Undo last action")
        print("  - F10: Save and finalize plan")
        print("  - F12: Exit recorder")
        print("======================================================")

        self._running = True

        # Start background OCR round watcher
        ocr_thread = threading.Thread(target=self._ocr_round_worker, daemon=True)
        ocr_thread.start()

        # Keyboard listener
        keyboard.hook(self._on_key_event)
        keyboard.add_hotkey("F8", self.undo_last_action)
        keyboard.add_hotkey("F10", self.save_plan)

        # Mouse click polling loop (Windows API GetAsyncKeyState)
        import ctypes
        user32 = ctypes.windll.user32
        VK_LBUTTON = 0x01

        was_pressed = False
        try:
            while self._running:
                if keyboard.is_pressed("F12"):
                    print("Exiting Live Recorder...")
                    break

                is_pressed = (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0
                if is_pressed and not was_pressed:
                    # Mouse button just went down
                    client_rect = self.window_mgr.get_client_rect()
                    self.coord_mapper.update_client_rect(client_rect)

                    cursor_x, cursor_y = pyautogui.position()
                    # Check if click is inside game window
                    left, top, width, height = client_rect
                    if left <= cursor_x <= left + width and top <= cursor_y <= top + height:
                        nx, ny = self.coord_mapper.screen_to_norm(cursor_x, cursor_y)
                        self._record_placement(nx, ny)

                was_pressed = is_pressed
                time.sleep(0.02)

        finally:
            self._running = False
            keyboard.unhook_all()
            print("Live Recorder Stopped.")
