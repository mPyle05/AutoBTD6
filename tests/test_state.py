import unittest
from autobtd6.core.state import GameState, ExecutionMode


class TestState(unittest.TestCase):
    def test_game_states(self):
        self.assertEqual(GameState.HOME.name, "HOME")
        self.assertEqual(GameState.IN_GAME.name, "IN_GAME")
        self.assertEqual(GameState.MAP_SELECTION.name, "MAP_SELECTION")

    def test_execution_modes(self):
        self.assertEqual(ExecutionMode.COLLECTION_EVENT.value, "collection")
        self.assertEqual(ExecutionMode.SINGLE_MAP.value, "single")
        self.assertEqual(ExecutionMode.FISHING.value, "fishing")
        self.assertEqual(ExecutionMode.RECORD.value, "record")


if __name__ == "__main__":
    unittest.main()
