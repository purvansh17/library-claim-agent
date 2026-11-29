import asyncio
import json
import os
import re
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

from .capture import analyze_frame
from .identification import GeminiVision, OpenLibrary, normalized
from .pricing import BOOK_APPRAISAL_THRESHOLD, EbayPrices, price_source, serpapi_enabled
from .run_debug import debug_index, debug_run
from .scene import Scene, SceneCorners, SceneKind, mark_corners, scan_scene
from .schemas import BookPrice, ItemPrice, Review, SweepInfo
from .sweep import Catalog, ShelfRow, Sweep, finish_sweep, scan_row
from .vision_trace import Vision, render_scene_overlay, write_json

ROOT = Path(__file__).resolve().parents[1]
LOCALES = {"US": "USD", "GB": "GBP"}
MAX_FRAME_BYTES = 4 * 1024 * 1024
SPOKEN_POSITIONS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


class StartSweep(BaseModel):
    country: Literal["US", "GB"] = "US"
    device: str = Field("Browser", max_length=200)


class Correction(BaseModel):
    unit: int = Field(ge=1, le=20)
    row: int = Field(ge=1, le=30)
    text: str = Field(min_length=1, max_length=240)
    input_mode: Literal["field", "browser_voice"] = "field"


class ManualOffer(BaseModel):
    ref_id: str = Field(max_length=60)
    kind: Literal["replacement", "used", "item-low", "item-high"]
    amount: float = Field(gt=0, le=1_000_000)
    url: HttpUrl
    condition: str = Field(min_length=1, max_length=60)


class BrowserEvent(BaseModel):
    event: Literal["camera_ready", "voice_played", "voice_finished", "voice_interrupted",
                   "voice_playback_failed", "voice_input_started", "voice_input_result", "voice_input_error"]
    cue: Literal["checking", "correction", "finish", "glare", "ready", "retry", "row", "scan", "start", "steady",
                 "test", "scene", "items", "measurement", "scene_retry"] | None = None
    reason: Literal["blocked", "media_error", "stalled", "audio_session", "user_action", "recognition_error",
                    "recognition_unavailable", "no_speech"] | None = None
    player: Literal["media_element"] | None = None
    elapsed_ms: int | None = Field(default=None, ge=0, le=60000)


async def jpeg_body(request: Request) -> bytes:
    if request.headers.get("content-type") != "image/jpeg":
        raise HTTPException(415, "Expected a JPEG camera frame.")
    jpeg = bytearray()
    async for chunk in request.stream():
        if len(jpeg) + len(chunk) > MAX_FRAME_BYTES:
            raise HTTPException(413, "Camera frame exceeds 4 MB.")
        jpeg.extend(chunk)
    return bytes(jpeg)


def create_app(run_root: Path, vision: Vision | None, catalog: Catalog, pricing: EbayPrices | None = None) -> FastAPI:
    app = FastAPI(title="Library contents claim agent")
    app.mount("/static", StaticFiles(directory=ROOT / "app/static"), name="static")
    sweeps: dict[UUID, Sweep] = {}

    def get_sweep(sweep_id: UUID) -> Sweep:
        if sweep_id not in sweeps:
            raise HTTPException(404, "Sweep not found.")
        return sweeps[sweep_id]

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(ROOT / "app/static/index.html")

    @app.get("/api/health")
    async def health() -> dict:
        return {"vision_configured": vision is not None, "pricing_configured": pricing is not None}

    @app.post("/api/sweeps", status_code=201)
    async def start(payload: StartSweep) -> dict:
        sweep_id = uuid4()
        info = SweepInfo(id=str(sweep_id), captured_at=datetime.now(timezone.utc).isoformat(),
                         device=payload.device, country=payload.country, currency=LOCALES[payload.country])
        root = run_root / info.id
        root.joinpath("frames").mkdir(parents=True)
        sweep = Sweep(info=info, root=root)
        sweeps[sweep_id] = sweep
        write_json(root / "run.json", {"sweep": info.model_dump(), "vision_model": vision.model if vision else None,
                                     "automatic_pricing": pricing is not None})
        sweep.event("sweep_started", country=info.country, currency=info.currency)
        return sweep.view()

    @app.post("/api/sweeps/{sweep_id}/browser-events", status_code=204)
    async def browser_event(sweep_id: UUID, payload: BrowserEvent) -> None:
        sweep = get_sweep(sweep_id)
        sweep.event("browser", **payload.model_dump(exclude_none=True))

    @app.get("/api/sweeps/{sweep_id}")
    async def state(sweep_id: UUID) -> dict:
        return get_sweep(sweep_id).view()

    @app.post("/api/sweeps/{sweep_id}/frames")
    async def frames(
        sweep_id: UUID, request: Request,
        unit: Annotated[int, Query(ge=1, le=20)] = 1,
        row: Annotated[int, Query(ge=1, le=30)] = 1,
        scan: bool = False,
        width_cm: Annotated[float | None, Query(ge=10, le=600)] = None,
        scene: SceneKind | None = None,
        paper: Literal["letter", "a4"] | None = None,
        zone: Annotated[int, Query(ge=1, le=8)] = 1,
        batch: Annotated[int | None, Query(ge=1, le=100000)] = None,
        sample: Annotated[int | None, Query(ge=1, le=30)] = None,
        framing: Literal["wide", "full"] | None = None,
    ) -> dict:
        sweep = get_sweep(sweep_id)
        if scan:
            sweep.scan_attempts += 1
            attempt = {"attempt": sweep.scan_attempts, "kind": scene or "shelf"}
            if batch is not None:
                attempt.update(batch=batch, sample=sample)
            if framing is not None:
                attempt["framing"] = framing
            attempt.update({"zone": zone, "paper": paper} if scene else {"unit": unit, "row": row, "width_cm": width_cm})
        else:
            attempt = {}
        try:
            jpeg = await jpeg_body(request)
        except HTTPException as exc:
            if scan:
                sweep.event("scan_rejected", **attempt, reason="invalid_upload", http_status=exc.status_code)
            raise
        if sweep.stage != "capturing":
            if scan:
                sweep.event("scan_rejected", **attempt, reason="sweep_ended")
            raise HTTPException(409, "The sweep has ended.")
        try:
            quality, sweep.previous, width, height = analyze_frame(jpeg, sweep.previous)
        except ValueError as exc:
            if scan:
                sweep.event("scan_rejected", **attempt, reason="unreadable_jpeg")
            raise HTTPException(422, str(exc)) from exc
        result = {"quality": asdict(quality), "quality_issues": quality.issues, "guidance": quality.guidance, "saved": False}
        if scene and quality.sharpness < 70:
            result["guidance"] = "Hold steady until the details and corners are sharp."
        elif scene and quality.motion is not None and quality.motion > 12:
            result["guidance"] = "Pause on this view before scanning."
        if not scan:
            sweep.preview_counts["checked"] += 1
            sweep.preview_counts.update(quality.issues)
            return result
        attempt.update({"quality": asdict(quality), "width_px": width, "height_px": height, "bytes": len(jpeg)})
        if not quality.can_scan:
            rejected_ref = f"rejected/attempt_{attempt['attempt']:04d}.jpg"
            rejected_path = sweep.root / rejected_ref
            try:
                rejected_path.parent.mkdir(exist_ok=True)
                rejected_path.write_bytes(jpeg)
            except OSError:
                rejected_ref = ""
            sweep.event("scan_rejected", **attempt, reason="quality_gate", issues=quality.issues, rejected_ref=rejected_ref)
            return result
        if vision is None:
            sweep.event("scan_rejected", **attempt, reason="vision_unconfigured")
            raise HTTPException(503, "Set GEMINI_API_KEY in .env and restart to recognize contents.")
        frame_ref = f"frames/frame_{sweep.frame_count + 1:04d}.jpg"
        if scene:
            if scene != "objects" and paper is None:
                sweep.event("scan_rejected", **attempt, reason="missing_paper_size")
                raise HTTPException(422, "Select the size of the paper reference before scanning the floor or wall.")
            key = scene, zone if scene == "objects" else 1
            previous_scene = sweep.scenes.get(key)
            if previous_scene and previous_scene.task and not previous_scene.task.done():
                sweep.event("scan_rejected", **attempt, reason="view_busy")
                raise HTTPException(409, "This view is already processing.")
            sweep.root.joinpath(frame_ref).write_bytes(jpeg)
            sweep.frame_count += 1
            sweep.event("scan_accepted", **attempt, frame_ref=frame_ref, recapture=previous_scene is not None)
            view = Scene(scene, frame_ref, paper or "", message=f"Reading {scene} from the saved frame.")
            sweep.scenes[key] = view
            view.task = asyncio.create_task(scan_scene(sweep, view, vision, jpeg, (width, height)))
            return {**result, "guidance": view.message, "saved": True, "frame_count": sweep.frame_count}
        if unit in sweep.skipped_units:
            sweep.event("scan_rejected", **attempt, reason="unit_skipped")
            raise HTTPException(409, "This shelving unit has been skipped.")
        key = (unit, row)
        shelf_row = sweep.rows.get(key)
        if shelf_row and (shelf_row.busy or shelf_row.manually_flagged or shelf_row.skipped):
            sweep.event("scan_rejected", **attempt, reason="row_busy_or_locked")
            raise HTTPException(409, "This row is already processing, skipped, or has a voice correction.")
        recapture = shelf_row is not None
        if shelf_row is None:
            shelf_row = ShelfRow(id=f"unit_{unit}_row_{row}")
            sweep.rows[key] = shelf_row
        sweep.root.joinpath(frame_ref).write_bytes(jpeg)
        sweep.frame_count += 1
        sweep.event("scan_accepted", **attempt, frame_ref=frame_ref, recapture=recapture)
        shelf_row.status = "processing"
        shelf_row.diagnostics_ref = None
        shelf_row.vision_ref = None
        shelf_row.live_books = None
        shelf_row.message = "Reading shelf spines from saved frame."
        shelf_row.task = asyncio.create_task(scan_row(
            sweep, shelf_row, vision, catalog, frame_ref, jpeg, width, height, width_cm,
        ))
        return {**result, "guidance": f"Scanning unit {unit}, row {row}.", "saved": True, "frame_count": sweep.frame_count}

    @app.post("/api/sweeps/{sweep_id}/corrections")
    async def correct(sweep_id: UUID, payload: Correction) -> dict:
        sweep = get_sweep(sweep_id)
        if sweep.stage != "capturing":
            raise HTTPException(409, "The sweep has ended.")
        text = normalized(payload.text)
        key = payload.unit, payload.row
        row = sweep.rows.get(key)
        if re.search(r"\b(skip (?:that |this |the )?shelf|those are not mine)\b", text):
            sweep.skipped_units.add(payload.unit)
            for (unit, _), candidate in sweep.rows.items():
                if unit == payload.unit:
                    candidate.skipped = True
                    if candidate.busy and candidate.task:
                        candidate.task.cancel()
            sweep.event("correction", action="skip_unit", unit=payload.unit, input_mode=payload.input_mode)
            return {"message": f"Skipped shelving unit {payload.unit}."}
        if not re.search(r"\b(first edition|signed|rare|antiquarian)\b", text):
            sweep.event("correction_rejected", reason="unsupported_command", unit=payload.unit, row=payload.row,
                        input_mode=payload.input_mode)
            raise HTTPException(422, "Try ‘skip that shelf’ or ‘book two is a first edition’.")
        if row is None or row.skipped or row.busy:
            sweep.event("correction_rejected", reason="row_unavailable", unit=payload.unit, row=payload.row,
                        input_mode=payload.input_mode)
            raise HTTPException(409, "Select a row with a completed scan before flagging a book.")
        position = re.search(r"\b(?:book|position) (?:number )?(\d+|" + "|".join(SPOKEN_POSITIONS) + r")\b", text)
        if position:
            value = position.group(1)
            number = int(value) if value.isdigit() else SPOKEN_POSITIONS.index(value) + 1
            matches = [book for book in row.books if book.position == number]
        else:
            matches = [book for book in row.books if book.title and f" {normalized(book.title)} " in f" {text} "]
        if len(matches) != 1:
            sweep.event("correction_rejected", reason="ambiguous_book", unit=payload.unit, row=payload.row,
                        input_mode=payload.input_mode)
            raise HTTPException(422, "Say a book position on the selected row so I can flag the correct copy.")
        book = matches[0]
        book.status = "needs_appraisal"
        book.replacement_cost = BookPrice()
        book.used_value = BookPrice()
        if book.title and "first edition" in text:
            book.edition = "First edition (claimant reported)"
        row.manually_flagged = True
        reason = Review(ref_id=book.id, reason="Claimant requested appraisal for this book.")
        if reason not in row.reviews:
            row.reviews.append(reason)
        sweep.event("correction", action="book_appraisal", book_id=book.id, frame_ref=book.frame_ref,
                    input_mode=payload.input_mode, first_edition="first edition" in text)
        return {"message": f"Book {book.position} flagged for appraisal."}

    @app.post("/api/sweeps/{sweep_id}/offers")
    async def save_offer(sweep_id: UUID, payload: ManualOffer) -> dict:
        sweep = get_sweep(sweep_id)
        if sweep.stage != "capturing":
            raise HTTPException(409, "Save offers before ending the sweep.")
        if payload.url.username or payload.url.password or not payload.condition.strip():
            raise HTTPException(422, "Use a public listing URL and enter the listed condition.")
        is_new = normalized(payload.condition) in {"new", "brand new"}
        if is_new == (payload.kind == "used"):
            raise HTTPException(422, "Use New for replacement or enter the listed secondhand condition for a used offer.")
        source = price_source(str(payload.url), sweep.info.currency, "Hand-checked listing")
        if payload.kind in {"replacement", "used"}:
            book = next((book for row in sweep.rows.values() if not row.skipped and not row.busy
                         for book in row.books if book.id == payload.ref_id), None)
            if book is None or book.status != "identified":
                raise HTTPException(409, "Select an identified book that is eligible for pricing.")
            if payload.amount >= BOOK_APPRAISAL_THRESHOLD:
                book.status = "needs_appraisal"
                book.replacement_cost = BookPrice()
                book.used_value = BookPrice()
                sweep.event("manual_offer", ref_id=book.id, outcome="appraisal_threshold", amount=payload.amount)
                return {"message": "Book flagged for appraisal at the price threshold."}
            field = "replacement_cost" if payload.kind == "replacement" else "used_value"
            setattr(book, field, BookPrice(**source.model_dump(), amount=payload.amount,
                                          condition_assumed=payload.condition.strip()))
        else:
            item = next((item for item in sweep.items() if item.id == payload.ref_id), None)
            if item is None or item.status == "needs_appraisal":
                raise HTTPException(409, "Select an item eligible for pricing.")
            price = item.replacement_cost
            if payload.kind == "item-low":
                if price.high_offer and payload.amount > price.high:
                    raise HTTPException(422, "The low offer must be no higher than the high offer.")
                item.replacement_cost = ItemPrice(**source.model_dump(), low=payload.amount,
                    high=price.high if price.high_offer else payload.amount, high_offer=price.high_offer)
            else:
                if not price.url or payload.amount < price.low or source.url == price.url:
                    raise HTTPException(422, "Enter the low offer first, then a higher offer from a distinct listing.")
                price.high = payload.amount
                price.high_offer = source
            item.status = "range" if item.replacement_cost.high_offer else "priced"
        sweep.event("manual_offer", ref_id=payload.ref_id, kind=payload.kind, outcome="saved", amount=payload.amount,
                    currency=sweep.info.currency, source=source.source)
        return {"message": "Saved the hand-checked offer."}

    @app.post("/api/sweeps/{sweep_id}/items/{item_id}/print")
    async def confirm_print(sweep_id: UUID, item_id: str) -> dict:
        sweep = get_sweep(sweep_id)
        item = next((item for item in sweep.items() if item.id == item_id), None)
        if sweep.stage != "capturing" or item is None or item.status != "needs_appraisal":
            raise HTTPException(409, "Select artwork awaiting appraisal during the sweep.")
        item.confirmed_print = True
        item.status = "unpriced"
        sweep.event("correction", action="confirm_print", item_id=item.id, frame_ref=item.frame_ref)
        return {"message": "Recorded that this artwork is a print."}

    @app.post("/api/sweeps/{sweep_id}/geometry/{kind}/{frame}")
    async def revise_geometry(
        sweep_id: UUID, kind: Literal["floor", "wall"], frame: str, payload: SceneCorners,
    ) -> dict:
        sweep = get_sweep(sweep_id)
        scene = sweep.scenes.get((kind, 1))
        if (sweep.stage != "capturing" or scene is None or Path(scene.frame_ref).stem != frame
                or (scene.task and not scene.task.done())):
            raise HTTPException(409, "Open the most recent completed capture of this surface.")
        revised = replace(scene)
        if not mark_corners(revised, payload):
            sweep.event("geometry_manual", frame_ref=scene.frame_ref, status="rejected",
                        **payload.model_dump(), **revised.measurement_debug)
            raise HTTPException(422, "The selected points did not give a usable rectangle. Check the corner order.")
        target = sweep.root / "diagnostics" / f"{frame}.json"
        evidence = json.loads(target.read_text()) if target.exists() else {}
        evidence["manual_geometry"] = {**payload.model_dump(), **revised.measurement_debug,
                                       "dimensions_m": revised.dimensions}
        target.parent.mkdir(exist_ok=True)
        write_json(target, evidence)
        try:
            render_scene_overlay(target.with_name(f"{frame}_manual.jpg"),
                                 (sweep.root / scene.frame_ref).read_bytes(), payload.model_dump())
        except (OSError, ValueError):
            sweep.event("debug_artifact_failed", frame_ref=scene.frame_ref, artifact="manual_overlay")
        sweep.scenes[kind, 1] = revised
        sweep.event("geometry_manual", frame_ref=scene.frame_ref, status="accepted", dimensions_m=revised.dimensions)
        return {"message": revised.message}

    @app.post("/api/sweeps/{sweep_id}/finish", status_code=202)
    async def finish(sweep_id: UUID) -> dict:
        sweep = get_sweep(sweep_id)
        if sweep.stage == "capturing":
            sweep.ended = time.monotonic()
        if sweep.stage in {"capturing", "failed"}:
            sweep.event("sweep_ended" if sweep.stage == "capturing" else "export_retry",
                        frame_count=sweep.frame_count, preview_quality=dict(sweep.preview_counts))
            sweep.stage = "finalizing"
            sweep.finish_task = asyncio.create_task(finish_sweep(sweep, pricing))
        return sweep.view()

    @app.get("/debug", response_class=HTMLResponse)
    def all_debug_runs() -> HTMLResponse:
        return HTMLResponse(debug_index(run_root), headers={"Cache-Control": "no-store"})

    @app.get("/runs/{sweep_id}/debug.html", response_class=HTMLResponse)
    def debug_view(sweep_id: UUID) -> HTMLResponse:
        root = run_root / str(sweep_id)
        if not root.joinpath("frames").is_dir():
            raise HTTPException(404, "Run not found.")
        return HTMLResponse(debug_run(root), headers={"Cache-Control": "no-store"})

    @app.get("/runs/{sweep_id}/{artifact}")
    async def download(sweep_id: UUID, artifact: Literal["claim_packet.json", "claim_report.html", "telemetry.json",
                                                        "run.json", "events.jsonl", "pricing.json", "summary.wav"]):
        path = run_root / str(sweep_id) / artifact
        if not path.is_file():
            raise HTTPException(404, "Artifact not found.")
        return FileResponse(path, media_type="audio/wav" if artifact == "summary.wav" else None,
                            headers={"Cache-Control": "no-store"} if artifact == "events.jsonl" else None)

    @app.get("/runs/{sweep_id}/rejected/{filename}")
    async def rejected_evidence(sweep_id: UUID, filename: str):
        path = run_root / str(sweep_id) / "rejected" / filename
        if not re.fullmatch(r"attempt_\d{4,}\.jpg", filename) or not path.is_file():
            raise HTTPException(404, "Attempt not found.")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/runs/{sweep_id}/frames/{filename}")
    async def evidence(sweep_id: UUID, filename: str):
        if not re.fullmatch(r"frame_\d{4,}\.jpg", filename):
            raise HTTPException(404, "Frame not found.")
        path = run_root / str(sweep_id) / "frames" / filename
        if not path.is_file():
            raise HTTPException(404, "Frame not found.")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/runs/{sweep_id}/diagnostics/{filename}")
    async def diagnostics(sweep_id: UUID, filename: str):
        if not re.fullmatch(r"frame_\d{4,}(?:\.json|_manual\.jpg)", filename):
            raise HTTPException(404, "Diagnostics not found.")
        path = run_root / str(sweep_id) / "diagnostics" / filename
        if not path.is_file():
            raise HTTPException(404, "Diagnostics not found.")
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @app.get("/runs/{sweep_id}/vision/{frame}/{origin}/{artifact:path}")
    async def vision_artifact(sweep_id: UUID, frame: str, origin: str, artifact: str):
        allowed = {"index.html", "request.json", "response.json", "observation.json", "boxes.json", "overlay.jpg"}
        valid_artifact = artifact in allowed or re.fullmatch(r"crops/spine_\d{3,}\.jpg", artifact)
        valid_origin = re.fullmatch(r"(?:live|historical|replay(?:_\d{2,})?)", origin)
        if not re.fullmatch(r"frame_\d{4,}", frame) or not valid_origin or not valid_artifact:
            raise HTTPException(404, "Vision artifact not found.")
        path = run_root / str(sweep_id) / "vision" / frame / origin / artifact
        if not path.is_file():
            raise HTTPException(404, "Vision artifact not found.")
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    return app


load_dotenv(ROOT / ".env")
api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
model_name = os.environ.get("GEMINI_VISION_MODEL", "gemini-3.8-flash")
pricing_key = os.environ.get("SERPAPI_API_KEY")
app = create_app(ROOT / "runs", GeminiVision(api_key, model_name) if api_key else None, OpenLibrary(),
                 EbayPrices(pricing_key) if pricing_key and serpapi_enabled() else None)
