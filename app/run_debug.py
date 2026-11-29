import json
import logging
import re
from collections import Counter
from html import escape
from pathlib import Path
from uuid import UUID

LOGGER = logging.getLogger(__name__)


def append_event(root: Path, event: dict) -> None:
    try:
        with (root / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        LOGGER.exception("Could not record a run event in %s", root.name)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_events(root: Path) -> tuple[list[dict], bool]:
    try:
        lines = (root / "events.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return read_json(root / "telemetry.json").get("events", []), False
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            # A running sweep can be appending the final line.
            continue
    return events, True


def link(href: str, label: str) -> str:
    return f'<a href="{escape(href, quote=True)}">{escape(label)}</a>'


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
body {{ margin: 1.5rem auto; max-width: 1080px; padding: 0 1rem; font: 16px/1.5 system-ui, sans-serif; color: #20292d; }}
a {{ color: #174e4b; }} article {{ border-top: 1px solid #cfdbdb; padding: .7rem 0; }} h3 {{ margin: 0; }}
nav {{ display: flex; flex-wrap: wrap; gap: .5rem 1rem; }} summary {{ cursor: pointer; }}
code, pre {{ overflow-wrap: anywhere; white-space: pre-wrap; }} li {{ margin: .25rem 0; }}
</style><main><h1>{escape(title)}</h1>{body}</main></html>"""


def debug_index(root: Path) -> str:
    runs = []
    for path in root.iterdir() if root.exists() else ():
        if not (path / "frames").is_dir():
            continue
        try:
            UUID(path.name)
        except ValueError:
            continue
        sweep = read_json(path / "claim_packet.json").get("sweep", {})
        if not sweep:
            sweep = read_json(path / "run.json").get("sweep", {})
        runs.append((sweep.get("captured_at", ""), path.name, sweep.get("device", "Saved run")))
    entries = "".join(f'<li>{link(f"/runs/{run_id}/debug.html", run_id)} · {escape(date)} · {escape(device)}</li>'
                      for date, run_id, device in sorted(runs, reverse=True))
    return page("Sweep debug runs", f'<p>{link("/", "Back to capture")}</p><ul>{entries}</ul>')


def debug_run(root: Path) -> str:
    packet = read_json(root / "claim_packet.json")
    meta = read_json(root / "run.json")
    telemetry = read_json(root / "telemetry.json")
    prices = read_json(root / "pricing.json")
    events, has_journal = read_events(root)
    links = [link("/debug", "All runs")]
    for file, label in (("claim_report.html", "Report"), ("claim_packet.json", "Packet"), ("run.json", "Run settings"),
                        ("events.jsonl", "Event log"), ("telemetry.json", "Telemetry"), ("pricing.json", "Pricing decisions")):
        if (root / file).is_file():
            links.append(link(file, label))
    totals = packet.get("totals", {})
    room = packet.get("room", {})
    counts = Counter(event.get("stage") for event in events)
    status = ("Finished" if telemetry else "Export failed" if counts["export_failed"] else
              "Packet saved" if packet else "Sweep in progress or interrupted")
    numbers = []
    if totals:
        measured = sum(bool(book.get("spine_height_cm")) for book in packet.get("books", []))
        numbers.append(f'{totals.get("book_count", 0)} books · {totals.get("books_identified", 0)} titles · '
                       f'{measured} measured spines · {len(packet.get("items", []))} other items · '
                       f'{len(packet.get("review_queue", []))} review flags')
    if room.get("floor_area_m2") or room.get("wall_area_m2"):
        numbers.append(f'Floor {room.get("floor_area_m2") or "unavailable"} m² · walls {room.get("wall_area_m2") or "unavailable"} m²')
    if "seconds_after_sweep" in telemetry:
        numbers.append(f'{telemetry["seconds_after_sweep"]} s from End sweep to packet')
    if has_journal:
        numbers.append(f'{counts["scan_accepted"]} accepted scans · {counts["scan_rejected"]} rejected attempts')
    usage = telemetry.get("usage", {})
    if usage:
        numbers.append(f'Gemini: {usage["gemini_calls"]} calls, {usage["input_tokens"]} input tokens, '
                       f'{usage["output_tokens"]} output tokens, {usage["thinking_tokens"]} thinking tokens · '
                       f'Open Library: {usage["http_requests"]} requests and {usage["cache_hits"]} cache hits · '
                       f'eBay: {usage["pricing_searches"]} search attempts')
    if prices:
        decisions = Counter(entry["reason"] for entry in prices.get("decisions", {}).values())
        numbers.append("Pricing: " + prices["status"].replace("_", " ") + " · " +
                       ", ".join(f'{number} {reason.replace("_", " ")}' for reason, number in decisions.most_common()))

    captures = []
    for frame in sorted((root / "frames").glob("frame_*.jpg")):
        path = f"diagnostics/{frame.stem}.json"
        diagnostic = read_json(root / path)
        kind = diagnostic.get("kind", "shelf")
        catalog = diagnostic.get("catalog", {})
        calibration = diagnostic.get("calibration", diagnostic.get("measurement", {}))
        findings = [diagnostic.get("shelf", kind)]
        if catalog:
            reasons = Counter(entry["reason"] for entry in catalog.get("spines", []))
            findings.append(", ".join(f'{count} {reason.replace("_", " ")}' for reason, count in reasons.most_common())
                            or catalog["status"].replace("_", " "))
        if calibration.get("reason"):
            findings.append(calibration["reason"].replace("_", " "))
        if diagnostic.get("manual_geometry"):
            findings.append("manual corners saved")
        frame_links = [link(f"frames/{frame.name}", "Input JPEG")]
        if diagnostic:
            frame_links.append(link(path, "Diagnostics JSON"))
        pages = sorted((root / "vision" / frame.stem).glob("*/index.html"))
        frame_links.extend(link(file.relative_to(root).as_posix(), f"{file.parent.name.title()} Gemini trace") for file in pages)
        if (root / "diagnostics" / f"{frame.stem}_manual.jpg").is_file():
            frame_links.append(link(f"diagnostics/{frame.stem}_manual.jpg", "Manual corners overlay"))
        captures.append(f'<article><h3>{escape(frame.name)}</h3><p>{escape(" · ".join(findings))}</p>'
                        f'<nav>{"".join(frame_links)}</nav></article>')

    timeline = []
    for event in events:
        stage = str(event.get("stage", "event")).replace("_", " ")
        elapsed = event.get("elapsed_seconds")
        prefix = f"{elapsed:.2f}s · " if isinstance(elapsed, (int, float)) else ""
        details = {key: value for key, value in event.items() if key not in {"stage", "elapsed_seconds"}}
        evidence = event.get("rejected_ref", "")
        image = f' · {link(evidence, "Rejected JPEG")}' if re.fullmatch(r"rejected/attempt_\d{4,}\.jpg", evidence) else ""
        timeline.append(f'<li><details><summary>{escape(prefix + stage)}{image}</summary>'
                        f'<pre>{escape(json.dumps(details, ensure_ascii=False, indent=2))}</pre></details></li>')
    source = "Live event log." if has_journal else "Archived run. This page uses the files recorded at the time."
    intro = f'<p>{status} · {source}</p>'
    if meta.get("vision_model"):
        intro += f'<p>Vision model · {escape(meta["vision_model"])}</p>'
    figures = "".join(f'<p>{escape(number)}</p>' for number in numbers)
    return page("Sweep debug", f'<nav>{"".join(links)}</nav>{intro}{figures}'
                f'<h2>Captured frames</h2>{"".join(captures) or "<p>No accepted frames.</p>"}'
                f'<h2>Timeline</h2><ol>{"".join(timeline)}</ol>')
