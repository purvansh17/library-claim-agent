import asyncio
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.identification import CatalogDecision, evaluate_work
from app.main import create_app
from app.schemas import RowObservation


class VisionFixture:
    model = "fixture-vision"

    def request_spec(self):
        return {"model": self.model, "prompt": "Identify each fixture spine.", "generation_config": {}}

    async def generate(self, jpeg, spec):
        observation = RowObservation.model_validate({
            "coverage": "complete",
            "shelf_edges": [100, 900],
            "spines": [
                {"box": [100, 580, 400, 605], "orientation": "vertical", "title_text": "",
                 "author_text": "", "publisher_text": "", "appraisal_signal": False},
                {"box": [200, 150, 600, 190], "orientation": "vertical", "title_text": "Fixture Title",
                 "author_text": "Fixture Author", "publisher_text": "", "appraisal_signal": False},
                {"box": [500, 210, 550, 510], "orientation": "horizontal", "title_text": "Fixture Title",
                 "author_text": "Fixture Author", "publisher_text": "", "appraisal_signal": False},
            ],
        })
        return {"text": observation.model_dump_json(), "usage_metadata": {"prompt_token_count": 16, "candidates_token_count": 32}}


class InvalidVisionFixture(VisionFixture):
    async def generate(self, jpeg, spec):
        return {"text": "invalid raw provider output", "usage_metadata": {}}


class BorderEdgesFixture(VisionFixture):
    async def generate(self, jpeg, spec):
        reply = await super().generate(jpeg, spec)
        observation = RowObservation.model_validate_json(reply["text"])
        observation.shelf_edges = [1, 999]
        return {**reply, "text": observation.model_dump_json()}


class CatalogFixture:
    async def verify(self, title, author):
        if title:
            return evaluate_work(title, author, [{"key": "/works/OL1W", "title": title, "author_name": [author]}])
        return CatalogDecision("no_spine_title")


class GatedCatalogFixture(CatalogFixture):
    def __init__(self):
        self.calls = 0
        self.release = Event()

    async def verify(self, title, author):
        if title:
            self.calls += 1
            if self.calls == 2:
                await asyncio.to_thread(self.release.wait, 5)
        return await super().verify(title, author)


def quality_frame() -> bytes:
    pattern = ((np.indices((480, 640)).sum(axis=0) // 5) % 2 * 135 + 55).astype(np.uint8)
    encoded, jpeg = cv2.imencode(".jpg", pattern)
    assert encoded
    return jpeg.tobytes()


class ShelfSweepTest(unittest.TestCase):
    def wait_for(self, client, base, predicate):
        for _ in range(100):
            state = client.get(base).json()
            if predicate(state):
                return state
            time.sleep(0.01)
        self.fail(f"Timed out waiting for sweep. Last response was {state}")

    def scan(self, client, base, unit=1):
        response = client.post(f"{base}/frames?scan=true&unit={unit}&width_cm=80", content=quality_frame(),
                               headers={"Content-Type": "image/jpeg"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["saved"])

    def test_rescan_corrections_and_evidence_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with TestClient(create_app(root, VisionFixture(), CatalogFixture())) as client:
                self.assertEqual(client.get("/").status_code, 200)
                start = client.post("/api/sweeps", json={"country": "GB", "device": "Test browser"})
                self.assertEqual(start.status_code, 201)
                sweep_id = start.json()["id"]
                base = f"/api/sweeps/{sweep_id}"
                self.scan(client, base)
                self.wait_for(client, base, lambda state: state["rows"][0]["status"] == "ready")
                self.scan(client, base)
                state = self.wait_for(client, base, lambda state: state["rows"][0]["status"] == "ready")
                self.assertEqual(len(state["rows"][0]["books"]), 3)
                self.assertEqual(state["frame_count"], 2)
                self.assertEqual([book["position"] for book in state["rows"][0]["books"]], [1, 2, 3])
                correction = client.post(f"{base}/corrections", json={
                    "unit": 1, "row": 1, "text": "Book two is a first edition",
                })
                self.assertEqual(correction.status_code, 200, correction.text)
                self.scan(client, base, unit=2)
                skip = client.post(f"{base}/corrections", json={"unit": 2, "row": 1, "text": "Skip that shelf"})
                self.assertEqual(skip.status_code, 200, skip.text)
                self.assertEqual(client.post(f"{base}/finish").status_code, 202)
                self.wait_for(client, base, lambda state: state["stage"] == "ready")

                run = f"/runs/{sweep_id}"
                packet = client.get(f"{run}/claim_packet.json").json()
                report = client.get(f"{run}/claim_report.html")
                self.assertEqual(packet["sweep"]["currency"], "GBP")
                self.assertEqual(set(packet), {"sweep", "room", "books", "items", "totals", "review_queue"})
                self.assertEqual(packet["totals"]["book_count"], 3)
                self.assertEqual(packet["totals"]["books_identified"], 2)
                self.assertEqual(packet["totals"]["excluded_from_totals"], 3)
                self.assertEqual(packet["totals"]["books_replacement_cost"], 0)
                self.assertEqual(packet["books"][1]["status"], "needs_appraisal")
                self.assertEqual(packet["books"][1]["spine_height_cm"], 30)
                self.assertEqual(packet["books"][1]["spine_thickness_cm"], 3.75)
                self.assertEqual(packet["books"][2]["status"], "unidentified")
                self.assertEqual(packet["books"][2]["title"], "")
                for book in packet["books"]:
                    self.assertEqual(book["frame_ref"], "frames/frame_0002.jpg")
                    self.assertTrue((root / sweep_id / book["frame_ref"]).is_file())
                    self.assertEqual(client.get(f"{run}/{book['frame_ref']}").status_code, 200)
                    self.assertIn(book["frame_ref"], report.text)
                self.assertEqual(client.get(f"{run}/telemetry.json").status_code, 200)
                diagnostics_ref = state["rows"][0]["diagnostics_ref"]
                self.assertEqual(diagnostics_ref, "diagnostics/frame_0002.json")
                self.assertEqual(client.get(f"{run}/diagnostics/frame_0001.json").status_code, 200)
                diagnostics = client.get(f"{run}/{diagnostics_ref}").json()
                self.assertEqual(diagnostics["frame_ref"], "frames/frame_0002.jpg")
                self.assertEqual(diagnostics["vision_model"], "fixture-vision")
                self.assertEqual(diagnostics["inside_width_cm"], 80)
                self.assertEqual(diagnostics["pixels_per_cm"], 6.4)
                observations = diagnostics["vision"]["observation"]["spines"]
                identified, _, blank = diagnostics["catalog"]["spines"]
                self.assertEqual(observations[identified["observation_index"]]["title_text"], "Fixture Title")
                self.assertEqual(identified["candidates"][0]["reason"], "eligible")
                self.assertEqual(identified["book_id"], packet["books"][0]["id"])
                self.assertEqual(observations[blank["observation_index"]]["title_text"], "")
                self.assertEqual(blank["reason"], "no_spine_title")
                trace = f"{run}/vision/frame_0002/live"
                self.assertEqual(state["rows"][0]["vision_ref"], "vision/frame_0002/live/index.html")
                request = client.get(f"{trace}/request.json").json()
                self.assertEqual(request["prompt"], "Identify each fixture spine.")
                self.assertEqual(request["image"]["sha256"], hashlib.sha256(quality_frame()).hexdigest())
                raw = client.get(f"{trace}/response.json").json()
                self.assertEqual(raw["status"], "complete")
                self.assertEqual(RowObservation.model_validate_json(raw["text"]).spines[1].title_text, "Fixture Title")
                self.assertEqual(client.get(f"{trace}/boxes.json").json()[1]["pixel_box_xyxy"], [96, 96, 122, 288])
                for asset in ("index.html", "overlay.jpg", "crops/spine_002.jpg"):
                    self.assertEqual(client.get(f"{trace}/{asset}").status_code, 200)

    def test_vision_trace_preserves_response_that_fails_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory), InvalidVisionFixture(), CatalogFixture())) as client:
                sweep_id = client.post("/api/sweeps", json={}).json()["id"]
                base = f"/api/sweeps/{sweep_id}"
                self.scan(client, base)
                state = self.wait_for(client, base, lambda state: state["rows"][0]["status"] == "review")
                trace = f"/runs/{sweep_id}/vision/frame_0001/live"
                self.assertEqual(state["rows"][0]["books"], [])
                response = client.get(f"{trace}/response.json").json()
                self.assertEqual(response["status"], "invalid_output")
                self.assertEqual(response["text"], "invalid raw provider output")
                self.assertTrue(response["validation_errors"])
                self.assertEqual(client.get(f"{trace}/observation.json").status_code, 404)

    def test_inventory_updates_while_a_catalog_check_is_pending(self):
        catalog = GatedCatalogFixture()
        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory), VisionFixture(), catalog)) as client:
                sweep_id = client.post("/api/sweeps", json={}).json()["id"]
                base = f"/api/sweeps/{sweep_id}"
                self.scan(client, base)
                try:
                    state = self.wait_for(client, base, lambda state: state["rows"][0]["live_books"] and
                                          any(book["status"] == "identified" for book in state["rows"][0]["live_books"]))
                    row = state["rows"][0]
                    self.assertEqual(row["status"], "processing")
                    self.assertEqual([book["status"] for book in row["live_books"]],
                                     ["identified", "checking", "unidentified"])
                    self.assertIn("3 of 3 spines measured", row["measurement_note"])
                    self.assertEqual(row["live_books"][1]["spine_height_cm"], 30)
                    self.assertEqual(row["live_books"][1]["spine_thickness_cm"], 3.75)
                    self.assertEqual(row["books"], [])
                finally:
                    catalog.release.set()
                state = self.wait_for(client, base, lambda state: state["rows"][0]["status"] == "ready")
                self.assertIsNone(state["rows"][0]["live_books"])
                self.assertEqual(len(state["rows"][0]["books"]), 3)

    def test_border_edges_explain_why_sizes_are_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory), BorderEdgesFixture(), CatalogFixture())) as client:
                sweep_id = client.post("/api/sweeps", json={}).json()["id"]
                base = f"/api/sweeps/{sweep_id}"
                self.scan(client, base)
                state = self.wait_for(client, base, lambda state: state["rows"][0]["status"] == "ready")
                row = state["rows"][0]
                self.assertEqual(len(row["books"]), 3)
                self.assertTrue(all(book["spine_height_cm"] == 0 for book in row["books"]))
                self.assertIn("photo borders", row["measurement_note"])
                self.assertEqual(client.post(f"{base}/finish").status_code, 202)
                self.wait_for(client, base, lambda state: state["stage"] == "ready")
                report = client.get(f"/runs/{sweep_id}/claim_report.html").text
                self.assertIn(row["measurement_note"], report)
                self.assertIn("Measured spine run unavailable.", report)
                self.assertIn("Spine (height × thickness)", report)

    def test_unconfigured_vision_returns_actionable_error(self):
        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory), None, CatalogFixture())) as client:
                self.assertFalse(client.get("/api/health").json()["vision_configured"])
                sweep_id = client.post("/api/sweeps", json={}).json()["id"]
                base = f"/api/sweeps/{sweep_id}"
                response = client.post(f"{base}/frames?scan=true", content=quality_frame(),
                                       headers={"Content-Type": "image/jpeg"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(client.get(base).json()["rows"], [])

    def test_catalog_requires_compatible_author_and_rejects_ambiguous_titles(self):
        results = [
            {"key": "/works/OL1W", "title": "Matching Title", "author_name": ["Amy Jones"]},
            {"key": "/works/OL2W", "title": "Matching Title", "author_name": ["Alex Smith"]},
        ]
        ambiguous = evaluate_work("Matching Title", "", results)
        self.assertIsNone(ambiguous.match)
        self.assertEqual(ambiguous.reason, "ambiguous")
        mismatch = evaluate_work("Matching Title", "Miller", results)
        self.assertIsNone(mismatch.match)
        self.assertEqual([candidate.reason for candidate in mismatch.candidates], ["author_mismatch"] * 2)
        self.assertEqual(evaluate_work("Matching Title", "Jones", results).match.author, "Amy Jones")
        self.assertIsNone(evaluate_work("Matching", "Jones", results).match)

    def test_catalog_matches_ampersands_and_and_in_titles(self):
        candidates = [
            {"key": "/works/OL1W", "title": "Love and Other Disasters", "author_name": ["Anita Kelly"]},
        ]
        decision = evaluate_work("Love & Other Disasters", "Anita Kelly", candidates)
        self.assertEqual(decision.reason, "matched")
        self.assertEqual(decision.match.score, 1.0)
        self.assertIsNone(evaluate_work("Love & Other Disasters", "Francine Pascal", candidates).match)
