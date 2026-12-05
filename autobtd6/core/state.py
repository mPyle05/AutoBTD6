"""
Game state representations and transitions.
"""

from enum import Enum, auto


class GameState(Enum):
    UNKNOWN = auto()
    HOME = auto()
    MAP_SELECTION = auto()
    IN_GAME = auto()
    COLLECTION_REWARD = auto()
    VETERAN_LEVEL_UP = auto()
    VICTORY = auto()
    DEFEAT = auto()
    PAUSED = auto()
    STOPPED = auto()


class ExecutionMode(Enum):
    COLLECTION_EVENT = "collection"
    SINGLE_MAP = "single"
    FISHING = "fishing"
    RECORD = "record"
    MIGRATE = "migrate"
