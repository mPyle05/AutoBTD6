"""
Coordinate conversion and resolution scaling for AutoBTD6.
Translates normalized (0.0 - 1.0) coordinates and legacy 3200x2000 pixels
to active game window client coordinates across any screen resolution and aspect ratio.
"""

from typing import Tuple, Union


class CoordinateMapper:
    def __init__(
        self,
        client_rect: Tuple[int, int, int, int] = (0, 0, 3200, 2000),
        base_resolution: Tuple[int, int] = (3200, 2000),
    ):
        """
        :param client_rect: (left, top, width, height) of game client area
        :param base_resolution: Reference resolution (width, height) of legacy configs
        """
        self.left, self.top, self.width, self.height = client_rect
        self.base_width, self.base_height = base_resolution

    def update_client_rect(self, client_rect: Tuple[int, int, int, int]) -> None:
        """Update window position and dimensions dynamically."""
        self.left, self.top, self.width, self.height = client_rect

    @property
    def scale_x(self) -> float:
        return self.width / self.base_width if self.base_width else 1.0

    @property
    def scale_y(self) -> float:
        return self.height / self.base_height if self.base_height else 1.0

    @property
    def template_scale(self) -> float:
        """Scalar scale factor relative to reference height."""
        return self.height / self.base_height if self.base_height else 1.0

    def legacy_to_norm(self, x: Union[int, float], y: Union[int, float]) -> Tuple[float, float]:
        """Convert 3200x2000 pixel coordinate to normalized (0.0 - 1.0)."""
        nx = max(0.0, min(1.0, x / self.base_width))
        ny = max(0.0, min(1.0, y / self.base_height))
        return round(nx, 4), round(ny, 4)

    def norm_to_legacy(self, nx: float, ny: float) -> Tuple[int, int]:
        """Convert normalized (0.0 - 1.0) coordinate to 3200x2000 reference pixel."""
        x = int(round(nx * self.base_width))
        y = int(round(ny * self.base_height))
        return x, y

    def norm_to_screen(self, nx: float, ny: float) -> Tuple[int, int]:
        """Convert normalized (0.0 - 1.0) coordinate to absolute screen pixel."""
        screen_x = int(round(self.left + (nx * self.width)))
        screen_y = int(round(self.top + (ny * self.height)))
        return screen_x, screen_y

    def screen_to_norm(self, screen_x: int, screen_y: int) -> Tuple[float, float]:
        """Convert absolute screen pixel to normalized coordinate within game client."""
        if self.width <= 0 or self.height <= 0:
            return 0.0, 0.0
        nx = (screen_x - self.left) / self.width
        ny = (screen_y - self.top) / self.height
        return round(max(0.0, min(1.0, nx)), 4), round(max(0.0, min(1.0, ny)), 4)

    def legacy_to_screen(self, x: int, y: int) -> Tuple[int, int]:
        """Direct conversion from legacy 3200x2000 pixel to current screen pixel."""
        nx, ny = self.legacy_to_norm(x, y)
        return self.norm_to_screen(nx, ny)

    def norm_rect_to_screen(
        self, nx: float, ny: float, nw: float, nh: float
    ) -> Tuple[int, int, int, int]:
        """Convert normalized bounding box (nx, ny, nw, nh) to screen (left, top, width, height)."""
        x, y = self.norm_to_screen(nx, ny)
        w = max(1, int(round(nw * self.width)))
        h = max(1, int(round(nh * self.height)))
        return x, y, w, h
