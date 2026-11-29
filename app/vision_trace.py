import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from math import ceil
from pathlib import Path
from typing import Literal, Protocol, TypeVar

import cv2
import numpy as np
from pydantic import BaseModel, ValidationError

from .schemas import RowObservation

LOGGER = logging.getLogger(__name__)
TraceOrigin = Literal["live", "historical", "replay"]
Observation = TypeVar("Observation", bound=BaseModel)
ORIGIN_LABELS = {"live": "Live Gemini request", "historical": "Historical evidence", "replay": "New Gemini replay"}


class Vision(Protocol):
    model: str

    def request_spec(self) -> dict: ...

    async def generate(self, jpeg: bytes, spec: dict) -> dict: ...


@dataclass(frozen=True)
class VisionTrace:
    run_root: Path
    frame_ref: str
    origin: TraceOrigin
    attempt: int = 1

    @property
    def frame_name(self) -> str:
        return Path(self.frame_ref).stem

    @property
    def directory(self) -> Path:
        name = self.origin if self.attempt == 1 else f"{self.origin}_{self.attempt:02d}"
        return self.run_root / "vision" / self.frame_name / name

    @property
    def page_ref(self) -> str:
        return (self.directory / "index.html").relative_to(self.run_root).as_posix()

    def write_request(self, jpeg: bytes, dimensions: tuple[int, int], spec: dict) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            write_json(self.directory / "request.json", {
                "source": self.origin,
                "attempt": self.attempt,
                "requested_at": datetime.now(timezone.utc).isoformat() if self.origin != "historical" else None,
                **spec,
                "image": {
                    "frame_ref": self.frame_ref, "mime_type": "image/jpeg", "sha256": hashlib.sha256(jpeg).hexdigest(),
                    "bytes": len(jpeg), "width_px": dimensions[0], "height_px": dimensions[1],
                },
            })
        except OSError:
            LOGGER.exception("Could not write vision request for %s", self.frame_ref)

    def write_result(self, response: dict, jpeg: bytes, observation: dict | None = None) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            write_json(self.directory / "response.json", response)
            if observation is not None:
                write_json(self.directory / "observation.json", observation)
        except OSError:
            LOGGER.exception("Could not write vision response for %s", self.frame_ref)
            return

        boxes = None
        overlay = False
        if observation is not None:
            try:
                if "spines" in observation:
                    boxes = render_boxes(self.directory, jpeg, observation["spines"])
                    write_json(self.directory / "boxes.json", boxes)
                else:
                    render_scene_overlay(self.directory / "overlay.jpg", jpeg, observation)
                    overlay = True
            except (OSError, cv2.error, ValueError):
                LOGGER.exception("Could not render vision crops for %s", self.frame_ref)
        try:
            catalog_available = self.origin == "live" or (
                self.origin == "historical" and (self.run_root / "diagnostics" / f"{self.frame_name}.json").is_file()
            )
            self.directory.joinpath("index.html").write_text(
                render_page(self, response, boxes, catalog_available, overlay), encoding="utf-8"
            )
        except OSError:
            LOGGER.exception("Could not write vision report for %s", self.frame_ref)


def write_json(path: Path, value) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def decode_jpeg(jpeg: bytes) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Could not decode saved JPEG")
    return image


def render_boxes(directory: Path, jpeg: bytes, spines: list[dict]) -> list[dict]:
    image = decode_jpeg(jpeg)
    height, width = image.shape[:2]
    annotated = image.copy()
    crop_dir = directory / "crops"
    crop_dir.mkdir(exist_ok=True)
    boxes = []
    for i, spine in enumerate(spines, start=1):
        y1, x1, y2, x2 = spine["box"]
        if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError(f"Invalid spine box at index {i - 1}")
        left, top = x1 * width // 1000, y1 * height // 1000
        right, bottom = ceil(x2 * width / 1000), ceil(y2 * height / 1000)
        ref = f"crops/spine_{i:03d}.jpg"
        if not cv2.imwrite(str(directory / ref), image[top:bottom, left:right]):
            raise OSError(f"Could not save {ref}")
        color = (50, 225, 255) if i % 2 == 0 else (112, 240, 72)
        cv2.rectangle(annotated, (left, top), (right - 1, bottom - 1), color, 2)
        label = str(i)
        label_top = max(0, top - 22)
        cv2.rectangle(annotated, (left, label_top), (left + 34, label_top + 22), (20, 25, 30), -1)
        cv2.putText(annotated, label, (left + 3, label_top + 17), cv2.FONT_HERSHEY_SIMPLEX, .48, color, 1, cv2.LINE_AA)
        boxes.append({
            "label": i, "observation_index": i - 1, "box": spine["box"],
            "pixel_box_xyxy": [left, top, right, bottom], "crop_ref": ref,
            **{key: value for key, value in spine.items() if key != "box"},
        })
    if not cv2.imwrite(str(directory / "overlay.jpg"), annotated):
        raise OSError("Could not save the annotated shelf frame")
    return boxes


def render_scene_overlay(path: Path, jpeg: bytes, observed: dict) -> None:
    image = decode_jpeg(jpeg)
    height, width = image.shape[:2]
    polygons = [("Paper", observed.get("reference", []), (25, 235, 255)),
                ("Surface", observed.get("surface", []), (110, 240, 75))]
    polygons.extend((f"Shelf {i}", points, (255, 170, 55)) for i, points in enumerate(observed.get("shelving", []), 1))
    for i, item in enumerate(observed.get("items", []), 1):
        points = item.get("face") or []
        if not points and len(item.get("box") or []) == 4:
            y1, x1, y2, x2 = item["box"]
            if x1 < x2 and y1 < y2:
                points = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        polygons.append((f"Item {i}", points, (235, 110, 210)))
    for label, points, color in polygons:
        if len(points) != 4 or any(not 0 <= axis <= 1000 for point in points for axis in point):
            continue
        vertices = np.int32([[x * (width - 1) // 1000, y * (height - 1) // 1000] for x, y in points])
        cv2.polylines(image, [vertices], True, color, 2)
        x, y = vertices[0]
        cv2.putText(image, label, (x, max(18, y - 5)), cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(image, label, (x, max(18, y - 5)), cv2.FONT_HERSHEY_SIMPLEX, .55, color, 1, cv2.LINE_AA)
    if not cv2.imwrite(str(path), image):
        raise OSError(f"Could not save scene overlay {path.name}")


def render_page(
    trace: VisionTrace, response: dict, boxes: list[dict] | None, diagnostics_available: bool, scene_overlay: bool = False,
) -> str:
    origin = ORIGIN_LABELS[trace.origin]
    if trace.attempt > 1:
        origin += f" · Attempt {trace.attempt}"
    status = escape(response["status"].replace("_", " "))
    title = f"{escape(trace.frame_name)} · {origin}"
    original_href = f"../../../{escape(trace.frame_ref, quote=True)}"
    source_note = response.get("note", "")
    note = f"<p>{escape(source_note)}</p>" if source_note else ""
    links = [f'<a href="{original_href}">Input JPEG</a>', '<a href="request.json">Request JSON</a>',
             '<a href="response.json">Response JSON</a>']
    if diagnostics_available:
        label = "Scene diagnostics" if "kind" in response else "Catalog diagnostics"
        links.append(f'<a href="../../../diagnostics/{trace.frame_name}.json">{label}</a>')
    if boxes is None:
        gallery = ""
        if scene_overlay:
            links.append('<a href="observation.json">Observation JSON</a>')
            gallery = '<a href="overlay.jpg"><img class="overlay" src="overlay.jpg" alt="Scene with model annotations"></a>'
    else:
        links.extend(['<a href="observation.json">Observation JSON</a>', '<a href="boxes.json">Box coordinates</a>'])
        crops = []
        for box in boxes:
            if "verified_title" in box:
                label = box["verified_title"] or "Unidentified in packet"
                author = box.get("verified_author", "")
            else:
                label = box.get("title_text") or "No title returned"
                author = box.get("author_text", "")
            ref = escape(box["crop_ref"], quote=True)
            crops.append(f'<li><a href="{ref}"><img src="{ref}" alt="Spine {box["label"]}" loading="lazy"></a>'
                         f'<div><strong>{box["label"]}. {escape(label)}</strong><br>{escape(author)}'
                         f'<br><code>{box["box"]}</code></div></li>')
        gallery = (f'<h2>Detected spines · {len(boxes)}</h2>'
                   '<a href="overlay.jpg"><img class="overlay" src="overlay.jpg" alt="Shelf with numbered spine boxes"></a>'
                   f'<ol class="crops">{"".join(crops)}</ol>')
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ margin: 1.5rem auto; max-width: 1050px; padding: 0 1rem; font: 16px/1.5 system-ui, sans-serif; color: #20292d; }}
a {{ color: #174e4b; }} nav {{ display: flex; flex-wrap: wrap; gap: .5rem 1.1rem; }}
.overlay {{ display: block; width: 100%; height: auto; }}
.crops {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); gap: 1rem; padding: 0; }}
.crops li {{ display: grid; grid-template-columns: 70px 1fr; gap: .7rem; align-items: center; padding: .65rem 0; border-bottom: 1px solid #cfdbdb; }}
.crops img {{ display: block; width: 70px; max-height: 130px; object-fit: contain; }} code {{ overflow-wrap: anywhere; }}
</style>
<main><h1>{title}</h1><p>{status}</p>{note}<nav>{''.join(links)}</nav>{gallery}</main></html>
"""


async def inspect_vision(
    vision: Vision, jpeg: bytes, trace: VisionTrace, dimensions: tuple[int, int]
) -> tuple[RowObservation, dict[str, int], float]:
    return await inspect_model(vision, jpeg, trace, dimensions, vision.request_spec(), RowObservation)


def model_tokens(reply: dict) -> dict[str, int]:
    usage = reply.get("usage_metadata") or {}
    return {
        "input_tokens": usage.get("prompt_token_count", 0) or 0,
        "output_tokens": usage.get("candidates_token_count", 0) or 0,
        "thinking_tokens": usage.get("thoughts_token_count", 0) or 0,
    } if usage else {}


async def inspect_model(
    vision: Vision, jpeg: bytes, trace: VisionTrace, dimensions: tuple[int, int],
    spec: dict, schema: type[Observation], *, kind: str | None = None,
) -> tuple[Observation, dict[str, int], float]:
    context = {"kind": kind} if kind else {}
    trace.write_request(jpeg, dimensions, spec)
    started = time.monotonic()
    try:
        async with asyncio.timeout(35):
            reply = await vision.generate(jpeg, spec)
    except (Exception, asyncio.CancelledError) as error:
        trace.write_result({
            "status": "cancelled" if isinstance(error, asyncio.CancelledError) else "request_failed",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "error_type": type(error).__name__, "http_status": getattr(error, "code", None),
            **context,
        }, jpeg)
        raise

    latency = round(time.monotonic() - started, 3)
    try:
        observation = schema.model_validate_json(reply.get("text") or "")
    except ValidationError as error:
        trace.write_result({
            "status": "invalid_output", "elapsed_seconds": latency, **reply, **context,
            "validation_errors": error.errors(include_url=False, include_context=False, include_input=False),
        }, jpeg)
        raise

    await asyncio.to_thread(trace.write_result, {"status": "complete", "elapsed_seconds": latency, **reply, **context}, jpeg,
                            observation.model_dump(mode="json"))
    return observation, model_tokens(reply), latency
