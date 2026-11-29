import asyncio
import json
import logging
import time
import wave
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

import numpy as np

from .capture import overlapping_spines, shelf_calibration, spine_dimensions
from .identification import CatalogDecision
from .packet import build_packet, pricing_reviews, render_report
from .pricing import EbayPrices
from .run_debug import append_event, read_json
from .scene import Scene, room_from_scenes
from .schemas import Book, Item, Review, SweepInfo
from .vision_trace import Vision, VisionTrace, inspect_vision, model_tokens, write_json
from .voice_summary import write_summary_audio

LOGGER = logging.getLogger(__name__)

CALIBRATION_GUIDANCE = {
    "missing_inside_width": "Enter the measured inside shelf width and scan this row again.",
    "invalid_or_frame_border_edges": "The shelf edges could not be separated from the photo borders. Step back and leave a little space at both sides.",
    "total_thickness_exceeds_shelf": "The estimated thicknesses exceed the shelf width. Face the shelf straight on and check for leaning books.",
}


class Catalog(Protocol):
    async def verify(self, title: str, author: str) -> CatalogDecision: ...


@dataclass
class ShelfRow:
    id: str
    books: list[Book] = field(default_factory=list)
    reviews: list[Review] = field(default_factory=list)
    task: asyncio.Task | None = None
    status: str = "preparing"
    complete: bool = False
    skipped: bool = False
    manually_flagged: bool = False
    message: str = ""
    measurement_note: str = ""
    diagnostics_ref: str | None = None
    vision_ref: str | None = None
    live_books: list[dict] | None = None

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()


@dataclass
class Sweep:
    info: SweepInfo
    root: Path
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    rows: dict[tuple[int, int], ShelfRow] = field(default_factory=dict)
    skipped_units: set[int] = field(default_factory=set)
    previous: np.ndarray | None = None
    frame_count: int = 0
    stage: str = "capturing"
    telemetry: list[dict] = field(default_factory=list)
    finish_task: asyncio.Task | None = None
    scenes: dict[tuple[str, int], Scene] = field(default_factory=dict)
    scan_attempts: int = 0
    preview_counts: Counter = field(default_factory=Counter)
    summary_audio_ready: bool = False

    def event(self, stage: str, **fields) -> None:
        event = {"stage": stage, "at": datetime.now(timezone.utc).isoformat(),
                 "elapsed_seconds": round(time.monotonic() - self.started, 3), **fields}
        self.telemetry.append(event)
        append_event(self.root, event)

    def items(self) -> list[Item]:
        return [item for scene in self.scenes.values() for item in scene.items]

    def view(self) -> dict:
        return {"id": self.info.id, "stage": self.stage, "frame_count": self.frame_count,
                "summary_audio_ready": self.summary_audio_ready,
                "scenes": [{"kind": kind, "zone": zone, "status": scene.status, "message": scene.message,
                            "frame_ref": scene.frame_ref} for (kind, zone), scene in self.scenes.items()],
                "room": room_from_scenes(list(self.scenes.values())).model_dump(),
                "items": [item.model_dump() for item in self.items()], "rows": [
            {"id": row.id, "unit": unit, "row": number, "status": row.status,
             "message": row.message, "measurement_note": row.measurement_note,
             "diagnostics_ref": row.diagnostics_ref, "vision_ref": row.vision_ref,
             "live_books": row.live_books,
             "books": [book.model_dump() for book in row.books]}
            for (unit, number), row in self.rows.items() if not row.skipped
        ]}


def save_diagnostics(sweep: Sweep, row: ShelfRow, frame_ref: str, diagnostics: dict) -> None:
    relative_path = f"diagnostics/{Path(frame_ref).stem}.json"
    target = sweep.root / relative_path
    try:
        target.parent.mkdir(exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(diagnostics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(target)
    except OSError:
        LOGGER.exception("Could not save diagnostics for %s in %s", frame_ref, sweep.info.id)
    else:
        row.diagnostics_ref = relative_path


async def scan_row(
    sweep: Sweep, row: ShelfRow, vision: Vision, catalog: Catalog, frame_ref: str, jpeg: bytes,
    image_width: int, image_height: int, width_cm: float | None,
) -> None:
    trace = VisionTrace(sweep.root, frame_ref, "live")
    diagnostics = {
        "frame_ref": frame_ref,
        "shelf": row.id,
        "image_width_px": image_width,
        "image_height_px": image_height,
        "vision_model": vision.model,
        "inside_width_cm": width_cm,
        "pixels_per_cm": None,
        "vision": {"status": "pending"},
        "catalog": {"status": "not_started", "spines": []},
    }
    started = time.monotonic()
    try:
        observed, tokens, vision_seconds = await inspect_vision(vision, jpeg, trace, (image_width, image_height))
    except asyncio.CancelledError:
        sweep.event("vision", row=row.id, frame_ref=frame_ref, ok=False, reason="cancelled")
        raise
    except Exception as error:
        LOGGER.warning("Vision failed for %s in %s (%s)", row.id, sweep.info.id, type(error).__name__)
        row.status = "review"
        row.message = "Book recognition failed. Try scanning this row again."
        review = Review(ref_id=row.id, reason=row.message)
        if review not in row.reviews:
            row.reviews.append(review)
        sweep.event("vision", row=row.id, frame_ref=frame_ref, ok=False, error_type=type(error).__name__,
                    seconds=round(time.monotonic() - started, 3),
                    **model_tokens(read_json(trace.directory / "response.json")))
        diagnostics["vision"] = {"status": "failed", "error_type": type(error).__name__}
        if (trace.directory / "index.html").is_file():
            row.vision_ref = diagnostics["vision_ref"] = trace.page_ref
        save_diagnostics(sweep, row, frame_ref, diagnostics)
        return
    if (trace.directory / "index.html").is_file():
        row.vision_ref = diagnostics["vision_ref"] = trace.page_ref
    sweep.event("vision", row=row.id, frame_ref=frame_ref, ok=True, seconds=vision_seconds, **tokens)

    scale, scale_reason = shelf_calibration(observed, image_width, width_cm)
    keep_previous = row.complete and (observed.coverage != "complete" or not observed.spines)
    diagnostics["pixels_per_cm"] = scale
    diagnostics["calibration"] = {"reason": scale_reason, "shelf_edges": observed.shelf_edges,
                                  "coverage": observed.coverage, "inside_width_cm": width_cm}
    diagnostics["vision"] = {"status": "complete", "observation": observed.model_dump(mode="json")}
    diagnostics["catalog"]["status"] = "skipped_previous_scan_kept" if keep_previous else "pending"
    save_diagnostics(sweep, row, frame_ref, diagnostics)

    if keep_previous:
        sweep.event("row_decision", row=row.id, frame_ref=frame_ref, reason="previous_scan_kept",
                    coverage=observed.coverage)
        row.status = "review"
        row.message = "Previous scan kept. Show both ends of the row without obstructions."
        return

    reviews = []
    if observed.coverage != "complete":
        reviews.append(Review(ref_id=row.id, reason=f"Shelf coverage {observed.coverage}. Rescan with both ends visible."))
    if not observed.spines:
        reviews.append(Review(ref_id=row.id, reason="No distinct spines found. Confirm the row is empty or recapture."))
    spines = sorted(enumerate(observed.spines), key=lambda entry: (entry[1].box[1], entry[1].box[0]))
    sizes = [spine_dimensions(spine, image_width, image_height, scale) for _, spine in spines]
    overlap = overlapping_spines([spine for _, spine in spines])
    if scale is not None and overlap:
        for index in overlap:
            sizes[index] = (0.0, 0.0)
        diagnostics["calibration"]["overlapping_spine_positions"] = sorted(index + 1 for index in overlap)
        reviews.append(Review(ref_id=row.id, reason="Some spine boxes overlap too much to measure reliably."))
    if width_cm is not None and scale is not None:
        total_thickness = sum(thickness for _, thickness in sizes)
        diagnostics["calibration"]["proposed_total_thickness_cm"] = round(total_thickness, 2)
        if total_thickness > width_cm * 1.25:
            scale = None
            scale_reason = diagnostics["calibration"]["reason"] = "total_thickness_exceeds_shelf"
            diagnostics["pixels_per_cm"] = None
            sizes = [(0.0, 0.0)] * len(spines)

    measured = sum(height > 0 for height, _ in sizes)
    row.measurement_note = ""
    if spines and scale is None:
        hint = CALIBRATION_GUIDANCE.get(scale_reason, "Show both inside shelf edges in one clear photo.")
        row.measurement_note = f"Spine sizes unavailable. {hint}"
        reviews.append(Review(ref_id=row.id, reason=row.measurement_note))
    elif spines and not measured:
        row.measurement_note = ("Spine sizes unavailable. The detected boxes overlap too much to measure reliably."
                                if overlap else
                                "Spine sizes unavailable. The detected spines gave sizes outside the accepted range.")
        reviews.append(Review(ref_id=row.id, reason=row.measurement_note))
    elif measured:
        row.measurement_note = (
            f"{measured} of {len(spines)} spines measured using a {width_cm:g} cm shelf width. "
            "Sizes are height × thickness."
        )
        if overlap:
            row.measurement_note += " Overlapping spine boxes need review."

    row.message = f"Found {len(spines)} spines. Checking catalog matches."
    live_books = [{"position": position, "title": "", "status": "checking",
                   "spine_height_cm": height, "spine_thickness_cm": thickness}
                  for position, (height, thickness) in enumerate(sizes, start=1)]
    row.live_books = live_books

    lookup_timings: dict[int, float] = {}

    async def check_spine(index: int, title: str, author: str) -> CatalogDecision:
        lookup_started = time.monotonic()
        try:
            decision = await catalog.verify(title, author)
        except Exception:
            decision = CatalogDecision("lookup_failed")
        finally:
            lookup_timings[index] = round(time.monotonic() - lookup_started, 3)
        match = decision.match
        live_books[index]["title"] = match.title if match else ""
        live_books[index]["status"] = "identified" if match else "unidentified"
        return decision

    started = time.monotonic()
    jobs = [asyncio.create_task(check_spine(index, spine.title_text, spine.author_text))
            for index, (_, spine) in enumerate(spines)]
    try:
        if jobs:
            await asyncio.wait(jobs, timeout=115)
        decisions = []
        for job in jobs:
            if not job.done():
                decision = CatalogDecision("lookup_timed_out")
            elif job.cancelled() or job.exception() is not None:
                decision = CatalogDecision("lookup_failed")
            else:
                decision = job.result()
            decisions.append(decision)
    finally:
        for job in jobs:
            if not job.done():
                job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
    sweep.event("catalog", row=row.id, frame_ref=frame_ref, queries=len(jobs),
                http_requests=sum(decision.cache_hit is False for decision in decisions),
                cache_hits=sum(decision.cache_hit is True for decision in decisions),
                decisions=dict(Counter(decision.reason for decision in decisions)),
                seconds=round(time.monotonic() - started, 3))

    books = []
    for position, ((spine_index, spine), decision, (height, thickness)) in enumerate(
        zip(spines, decisions, sizes, strict=True), start=1,
    ):
        match = decision.match
        book_id = f"{row.id}_book_{position:02d}"
        diagnostics["catalog"]["spines"].append({
            "position": position, "book_id": book_id, "observation_index": spine_index, **asdict(decision),
            "query": {"vision_title": spine.title_text, "vision_author": spine.author_text},
            "lookup_seconds": lookup_timings.get(position - 1),
            "measurement": {"height_cm": height or None, "thickness_cm": thickness or None,
                            "reason": "accepted" if height else ("no_scale" if scale is None else "out_of_range")},
        })
        status = "identified" if match else "unidentified"
        if spine.appraisal_signal:
            status = "needs_appraisal"
            reviews.append(Review(ref_id=book_id, reason="Potential collectible or special edition."))
        if not match:
            reviews.append(Review(ref_id=book_id, reason="Spine text could not be verified against the catalog."))
        if scale is not None and not height:
            reviews.append(Review(ref_id=book_id, reason="Spine dimensions outside the accepted range."))
        books.append(Book(id=book_id, shelf=row.id, position=position, frame_ref=frame_ref, status=status,
                          title=match.title if match else "", author=match.author if match else "",
                          id_confidence=match.score if match else 0.0, catalog_url=match.url if match else "",
                          visible_publisher=spine.publisher_text, spine_box=tuple(spine.box),
                          spine_height_cm=height, spine_thickness_cm=thickness,
                          scale_method="known shelf width, near-frontal frame" if height else ""))

    diagnostics["catalog"]["status"] = "complete"
    save_diagnostics(sweep, row, frame_ref, diagnostics)
    row.books = books
    row.live_books = None
    row.reviews = reviews
    row.complete = observed.coverage == "complete" and bool(books)
    row.status = "ready" if row.complete else "review"
    unidentified = sum(not book.title for book in books)
    sweep.event("row_decision", row=row.id, frame_ref=frame_ref, status=row.status, coverage=observed.coverage,
                spines=len(books), unidentified=unidentified, measured=measured,
                calibration=diagnostics["calibration"]["reason"])
    row.message = f"Logged {len(books)} books. {unidentified} unidentified."
    if not row.complete:
        row.message += " Show both ends of the row and check for obstructions before rescanning."
    elif unidentified and (scale is not None or width_cm is None):
        row.message += " Try a steadier or closer view with both ends visible."


async def finish_sweep(sweep: Sweep, pricing: EbayPrices | None = None) -> None:
    ended = sweep.ended if sweep.ended is not None else time.monotonic()
    sweep.info.duration_s = round(ended - sweep.started)
    pending = [row.task for row in sweep.rows.values() if row.busy and row.task and not row.skipped]
    pending.extend(scene.task for scene in sweep.scenes.values() if scene.task and not scene.task.done())
    if pending:
        wait_started = time.monotonic()
        results = await asyncio.gather(*pending, return_exceptions=True)
        sweep.event("wait_for_scans", waiting_for=len(pending), seconds=round(time.monotonic() - wait_started, 3),
                    errors=[type(result).__name__ for result in results if isinstance(result, BaseException)])
    rows = [row for _, row in sorted(sweep.rows.items()) if not row.skipped]
    books = [book for row in rows for book in row.books]
    reviews = [review for row in rows for review in row.reviews]
    items = sweep.items()
    room = room_from_scenes(list(sweep.scenes.values()))
    priced_at = time.monotonic()
    pricing_trace = {"status": "disabled", "provider": None, "searches": {}, "decisions": {
        line.id: {"reason": line.status if line.status in {"unidentified", "needs_appraisal"} else "auto_lookup_disabled"}
        for line in books + items
    }}
    if pricing:
        try:
            pricing_trace = await pricing.enrich(sweep.info, books, items)
        except Exception as error:
            LOGGER.warning("Pricing failed for run %s (%s)", sweep.info.id, type(error).__name__)
            pricing_trace.update(status="failed", provider="SerpApi eBay", error_type=type(error).__name__)
            for decision in pricing_trace["decisions"].values():
                if decision["reason"] == "auto_lookup_disabled":
                    decision["reason"] = "pricing_error"
    for line in books + items:
        entry = pricing_trace["decisions"].setdefault(line.id, {"reason": "not_evaluated"})
        sources = {"replacement_cost": line.replacement_cost}
        if isinstance(line, Book):
            sources["used_value"] = line.used_value
        entry["packet_offers"] = {field: offer.model_dump() for field, offer in sources.items() if offer.url}
        if not pricing and entry["packet_offers"]:
            entry["reason"] = "hand_checked_offers"
    pricing_trace.update(country=sweep.info.country, currency=sweep.info.currency)
    try:
        write_json(sweep.root / "pricing.json", pricing_trace)
    except OSError:
        sweep.event("debug_artifact_failed", artifact="pricing.json")
    sweep.event("pricing", status=pricing_trace["status"], automatic=pricing is not None,
                search_count=pricing_trace.get("search_requests", len(pricing_trace["searches"])),
                book_offers=sum(bool(book.replacement_cost.url) + bool(book.used_value.url) for book in books),
                items_with_offers=sum(bool(item.replacement_cost.url) for item in items),
                seconds=round(time.monotonic() - priced_at, 3))
    if room.floor_area_ft2 is None or room.wall_area_ft2 is None:
        reviews.append(Review(ref_id="room", reason="Floor or wall area lacks a usable calibrated view."))
    if room.shelved_wall_area_ft2 is None:
        reviews.append(Review(ref_id="room", reason="Shelving-covered wall area is unmeasured."))
    else:
        reviews.append(Review(ref_id="room", reason="Shelving-covered area covers the captured wall only."))
    if not items:
        reviews.append(Review(ref_id="items", reason="No non-book items were recorded."))
    for scene in sweep.scenes.values():
        if scene.status != "ready":
            reviews.append(Review(ref_id=scene.frame_ref, reason=scene.message))
    reviews.extend(pricing_reviews(books, items, reviews))
    for item in items:
        if item.status == "needs_appraisal":
            reviews.append(Review(ref_id=item.id, reason="Artwork needs appraisal unless confirmed as a print."))
        if not all((item.dimensions_cm.w, item.dimensions_cm.h, item.dimensions_cm.d)):
            reviews.append(Review(ref_id=item.id, reason="One or more dimensions lack evidence."))
    packet = build_packet(sweep.info, books, reviews, room, items)
    try:
        write_json(sweep.root / "claim_packet.json", packet.model_dump(mode="json"))
        report = sweep.root / "claim_report.html"
        temporary = report.with_suffix(".tmp")
        temporary.write_text(render_report(packet, pricing_trace), encoding="utf-8")
        temporary.replace(report)
        try:
            write_summary_audio(sweep.root / "summary.wav", packet)
        except (OSError, wave.Error, EOFError, ValueError, KeyError) as error:
            LOGGER.warning("Summary audio unavailable for run %s (%s)", sweep.info.id, type(error).__name__)
            sweep.event("summary_audio_failed", error_type=type(error).__name__)
        else:
            sweep.summary_audio_ready = True
            sweep.event("summary_audio_ready", book_count=packet.totals.book_count,
                        books_identified=packet.totals.books_identified, item_count=len(packet.items))
        events = sweep.telemetry
        usage = {key: sum(event.get(key, 0) for event in events)
                 for key in ("input_tokens", "output_tokens", "thinking_tokens", "http_requests", "cache_hits")}
        usage["gemini_calls"] = sum(event["stage"] == "vision" or event["stage"].startswith("scene_") for event in events)
        usage["pricing_searches"] = sum(event.get("search_count", 0) for event in events)
        usage["billed_cost"] = None
        write_json(sweep.root / "telemetry.json", {
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "seconds_after_sweep": round(time.monotonic() - ended, 3),
            "usage": usage,
            "preview_quality": dict(sweep.preview_counts),
            "events": events,
        })
    except OSError as error:
        LOGGER.exception("Failed to write packet for %s", sweep.info.id)
        sweep.stage = "failed"
        sweep.event("export_failed", error_type=type(error).__name__)
    else:
        sweep.stage = "ready"
        sweep.event("packet_ready", seconds_after_sweep=round(time.monotonic() - ended, 3))
