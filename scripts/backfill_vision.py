import argparse
import asyncio
import hashlib
import json
import os
from collections import defaultdict
from html import escape
from itertools import count
from pathlib import Path

from dotenv import load_dotenv

from app.identification import GeminiVision
from app.vision_trace import ORIGIN_LABELS, VisionTrace, decode_jpeg, inspect_vision

ROOT = Path(__file__).resolve().parents[1]


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def backfill_historical(run: Path, frame_ref: str, jpeg: bytes, dimensions: tuple[int, int], books: list[dict]) -> None:
    trace = VisionTrace(run, frame_ref, "historical")
    diagnostic = read_json(run / "diagnostics" / f"{trace.frame_name}.json")
    original = diagnostic.get("vision", {}).get("observation")
    if original is not None:
        status = "original_observation_available"
        note = "The original parsed Gemini observation was preserved in the scan diagnostics. The original request details and raw response text were not recorded."
    elif books:
        status = "packet_evidence_only"
        note = "The claim packet preserved the original boxes and verified work fields. The original Gemini transcription and request details were not recorded."
        original = {"spines": [{
            "box": book["spine_box"], "book_id": book["id"], "verified_title": book.get("title", ""),
            "verified_author": book.get("author", ""),
        } for book in books]}
    else:
        status = "input_only"
        note = "The original JPEG was preserved. The run has no saved observation or packet boxes for this frame."
    trace.write_request(jpeg, dimensions, {
        "model": diagnostic.get("vision_model"), "prompt": None, "generation_config": None,
    })
    trace.write_result({"status": status, "text": None, "note": note}, jpeg, original)


def replay_trace(run: Path, frame_ref: str, jpeg: bytes, spec: dict) -> VisionTrace | None:
    digest = hashlib.sha256(jpeg).hexdigest()
    for attempt in count(1):
        trace = VisionTrace(run, frame_ref, "replay", attempt)
        if not trace.directory.exists():
            return trace
        status = read_json(trace.directory / "response.json").get("status")
        if status == "complete" and (trace.directory / "boxes.json").is_file():
            request = read_json(trace.directory / "request.json")
            if request.get("image", {}).get("sha256") == digest and all(
                request.get(key) == value for key, value in spec.items()
            ):
                return None


def write_index(root: Path, runs: list[Path]) -> None:
    sections = []
    for run in runs:
        packet = read_json(run / "claim_packet.json")
        sweep = packet.get("sweep", {})
        if "Diagnostic replay" in sweep.get("device", ""):
            category = "Earlier diagnostic replay"
        elif "iPhone" in sweep.get("device", ""):
            category = "iPhone sweep"
        else:
            category = "Desktop sweep"
        frames = []
        for frame in sorted((run / "frames").glob("frame_*.jpg")):
            pages = []
            diagnostics = run / "diagnostics" / f"{frame.stem}.json"
            kind = read_json(diagnostics).get("kind")
            if kind in {"floor", "wall", "objects"}:
                href = escape(diagnostics.relative_to(root).as_posix(), quote=True)
                pages.append(f'<a href="{href}">{kind.title()} diagnostics</a>')
            for page in sorted((run / "vision" / frame.stem).glob("*/index.html")):
                name = page.parent.name
                label = ORIGIN_LABELS.get(name, name.replace("_", " "))
                href = escape(page.relative_to(root).as_posix(), quote=True)
                pages.append(f'<a href="{href}">{escape(label)}</a>')
            source = escape(frame.relative_to(root).as_posix(), quote=True)
            frames.append(f'<li><a href="{source}">{escape(frame.name)}</a> {" · ".join(pages)}</li>')
        details = f'<ul>{"".join(frames)}</ul>' if frames else "<p>No saved frames.</p>"
        sections.append(f'<section><h2>{category}</h2><p><code>{escape(run.name)}</code> '
                        f'{escape(sweep.get("captured_at", ""))}</p>{details}</section>')
    root.joinpath("vision_index.html").write_text(f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Vision debug runs</title><style>
body {{ margin: 1.5rem auto; max-width: 780px; padding: 0 1rem; font: 16px/1.5 system-ui, sans-serif; }}
h2 {{ margin-bottom: .25rem; }} p {{ margin: .25rem 0 .6rem; }} a {{ color: #174e4b; }} li {{ margin: .35rem 0; }}
</style><main><h1>Vision debug runs</h1>
<p>Historical evidence comes from the original saved artifacts. A Gemini replay is a new inference on the input JPEG.</p>
{''.join(sections)}</main></html>
""", encoding="utf-8")


async def backfill(root: Path, vision: GeminiVision | None) -> int:
    runs = sorted((path for path in root.iterdir() if (path / "frames").is_dir()),
                  key=lambda path: read_json(path / "claim_packet.json").get("sweep", {}).get("captured_at", ""),
                  reverse=True)
    failed = 0
    for run in runs:
        by_frame = defaultdict(list)
        for book in read_json(run / "claim_packet.json").get("books", []):
            by_frame[book["frame_ref"]].append(book)
        for image in sorted((run / "frames").glob("frame_*.jpg")):
            diagnostics = read_json(run / "diagnostics" / f"{image.stem}.json")
            if diagnostics.get("kind") in {"floor", "wall", "objects"}:
                continue
            frame_ref = image.relative_to(run).as_posix()
            live = VisionTrace(run, frame_ref, "live")
            if (live.directory / "request.json").is_file():
                continue
            jpeg = image.read_bytes()
            height, width = decode_jpeg(jpeg).shape[:2]
            backfill_historical(run, frame_ref, jpeg, (width, height), by_frame[frame_ref])
            if vision is None:
                continue
            trace = replay_trace(run, frame_ref, jpeg, vision.request_spec())
            if trace is None:
                continue
            try:
                observed, _, latency = await inspect_vision(vision, jpeg, trace, (width, height))
                print(f"{run.name}/{image.name} · {len(observed.spines)} boxes · {latency:.2f} s", flush=True)
            except Exception as error:
                failed += 1
                print(f"{run.name}/{image.name} · replay failed ({type(error).__name__})", flush=True)
            await asyncio.sleep(1)
    write_index(root, runs)
    print(f"Index: {root / 'vision_index.html'}", flush=True)
    return int(failed > 0)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Build vision debug artifacts for existing capture runs.")
    parser.add_argument("--replay", action="store_true", help="Send saved JPEGs to Gemini for new, separately labeled traces.")
    args = parser.parse_args()
    vision = None
    if args.replay:
        load_dotenv(ROOT / ".env")
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            parser.error("Set GEMINI_API_KEY in .env to replay saved frames.")
        vision = GeminiVision(key, os.getenv("GEMINI_VISION_MODEL", "gemini-3.8-flash"))
    try:
        return await backfill(ROOT / "runs", vision)
    finally:
        if vision is not None:
            await vision.client.aio.aclose()
            vision.client.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
