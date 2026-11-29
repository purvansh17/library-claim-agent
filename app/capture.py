from dataclasses import dataclass

import cv2
import numpy as np

from .schemas import RowObservation, SpineObservation


@dataclass(frozen=True)
class FrameQuality:
    sharpness: float
    bright_fraction: float
    motion: float | None

    @property
    def guidance(self) -> str:
        if self.sharpness < 70:
            return "Hold steady or move closer so the spine text is sharp."
        if self.bright_fraction > 0.15:
            return "Tilt the camera a little to reduce bright reflections."
        if self.motion is not None and self.motion > 12:
            return "Pause briefly with the full shelf row in view."
        return "Frame is steady. Scan when both ends of the row are visible."

    @property
    def can_scan(self) -> bool:
        return self.sharpness >= 70 and self.bright_fraction <= 0.15 and (
            self.motion is None or self.motion <= 12
        )

    @property
    def issues(self) -> list[str]:
        return [reason for reason, failed in (("blur", self.sharpness < 70), ("glare", self.bright_fraction > .15),
                                              ("motion", self.motion is not None and self.motion > 12)) if failed]


def analyze_frame(jpeg: bytes, previous: np.ndarray | None) -> tuple[FrameQuality, np.ndarray, int, int]:
    if not jpeg.startswith(b"\xff\xd8"):
        raise ValueError("Send a JPEG camera frame.")
    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None or min(image.shape) < 120:
        raise ValueError("The camera frame is unreadable or too small.")
    height, width = image.shape
    resize = 640 / max(height, width)
    preview = cv2.resize(image, (round(width * resize), round(height * resize)), interpolation=cv2.INTER_AREA)
    motion = None
    if previous is not None and previous.shape == preview.shape:
        motion = float(cv2.absdiff(preview, previous).mean())
    quality = FrameQuality(
        sharpness=float(cv2.Laplacian(preview, cv2.CV_64F).var()),
        bright_fraction=float((preview >= 250).mean()),
        motion=motion,
    )
    return quality, preview, width, height


def shelf_calibration(row: RowObservation, image_width: int, inside_width_cm: float | None) -> tuple[float | None, str]:
    if inside_width_cm is None:
        return None, "missing_inside_width"
    if row.coverage != "complete":
        return None, f"coverage_{row.coverage}"
    if len(row.shelf_edges) != 2:
        return None, "missing_shelf_edges"
    left, right = row.shelf_edges
    if not 25 <= left < right <= 975:
        return None, "invalid_or_frame_border_edges"
    if right - left < 200:
        return None, "edge_span_too_small"
    return (right - left) * image_width / (1000 * inside_width_cm), "accepted"


def overlapping_spines(spines: list[SpineObservation]) -> set[int]:
    affected = set()
    for index, first in enumerate(spines):
        if first.orientation != "vertical":
            continue
        top, left, bottom, right = first.box
        for other_index in range(index + 1, len(spines)):
            second = spines[other_index]
            if second.orientation != "vertical":
                continue
            other_top, other_left, other_bottom, other_right = second.box
            overlap_x = max(0, min(right, other_right) - max(left, other_left))
            overlap_y = max(0, min(bottom, other_bottom) - max(top, other_top))
            if (overlap_x > 0.5 * min(right - left, other_right - other_left)
                    and overlap_y > 0.5 * min(bottom - top, other_bottom - other_top)):
                affected.update((index, other_index))
    return affected


def shelf_scale(row: RowObservation, image_width: int, inside_width_cm: float | None) -> float | None:
    return shelf_calibration(row, image_width, inside_width_cm)[0]


def spine_dimensions(
    spine: SpineObservation, image_width: int, image_height: int, pixels_per_cm: float | None
) -> tuple[float, float]:
    if pixels_per_cm is None:
        return 0.0, 0.0
    top, left, bottom, right = spine.box
    width = (right - left) * image_width / 1000
    height = (bottom - top) * image_height / 1000
    if spine.orientation == "horizontal":
        height, width = width, height
    height_cm, thickness_cm = height / pixels_per_cm, width / pixels_per_cm
    if not (5 <= height_cm <= 65 and 0.1 <= thickness_cm <= 20):
        return 0.0, 0.0
    return round(height_cm, 1), round(thickness_cm, 2)
