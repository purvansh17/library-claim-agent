import asyncio
import hashlib
import io
import json
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import cv2
import httpx
import numpy as np
from fastapi.testclient import TestClient

from app.main import create_app
from app.packet import build_packet, render_report
from app.pricing import EbayPrices, Offer, item_match_reason, item_query, listing_offers
from app.schemas import Book, Item, SweepInfo
from app.scene import Scene, SceneObservation, apply_observation
from test_shelf_sweep import CatalogFixture, VisionFixture, quality_frame

REFERENCE = [[400, 400], [450, 400], [450, 450], [400, 450]]
SURFACE = [[50, 100], [950, 100], [950, 575], [50, 575]]


class SceneFixture(VisionFixture):
    async def generate(self, jpeg, spec):
        if "Capture kind:" not in spec["prompt"]:
            return await super().generate(jpeg, spec)
        objects = "Capture kind: objects" in spec["prompt"]
        wall = "Capture kind: wall" in spec["prompt"]
        return {"text": json.dumps({
            "reference": REFERENCE,
            "surface": [] if objects else SURFACE,
            "shelving": [[[300, 275], [550, 275], [550, 535], [300, 535]]] if wall else [],
            "shelving_complete": wall,
            "items": [
                {"category": "Bookshelf", "description": "Open shelving", "material": "Wood", "brand_model": "",
                 "artwork": False, "face": [[300, 275], [550, 275], [550, 535], [300, 535]]},
                {"category": "Portrait", "description": "Framed picture", "material": "", "brand_model": "",
                 "artwork": True, "face": []},
            ] if objects else [],
        })}


class RoomSweepTest(unittest.TestCase):
    def test_item_search_excludes_the_incorrect_saved_run_listings(self):
        cases = [
            ("musical instrument", "acoustic guitar", "YAMAHA",
             " yamaha musical instrument silver cloth cork grease key oil paper ", " guitar "),
            ("footwear", "Left Under Armour slide sandal", "Under Armour",
             " under armour valsetz athletic shoe sneakers boot footwear ", " slide "),
            ("plush toy", "Large Snorlax plush toy", "Pokemon",
             " pokemon sleeping jolteon plush stuffed toy ", " snorlax "),
        ]
        for category, description, brand, incorrect_title, expected_query in cases:
            item = Item(id="item", category=category, description=description, brand_model=brand,
                        frame_ref="frames/frame_0001.jpg", status="unpriced")
            query, keywords, _ = item_query(item)
            self.assertIn(expected_query, f" {query.lower()} ")
            offer = Offer(20, "https://example.com/1", incorrect_title, "new", True, "")
            self.assertNotEqual(item_match_reason(offer, keywords), "comparable")

    def test_matching_left_and_right_footwear_become_one_item(self):
        def observed(description):
            return {"category": "footwear", "description": description, "material": "",
                    "brand_model": "Under Armour", "artwork": False, "face": [], "box": []}
        observation = SceneObservation.model_validate({
            "reference": [], "surface": [], "shelving": [], "shelving_complete": False,
            "items": [observed("Left Under Armour slide sandal"), observed("Right Under Armour slide sandal")],
        })
        scene = Scene("objects", "frames/frame_0001.jpg", "")
        apply_observation(scene, observation)
        self.assertEqual(len(scene.items), 1)
        self.assertTrue(scene.items[0].description.startswith("Pair of "))
        self.assertEqual(scene.measurement_debug["items"][1]["reason"], "paired_footwear")

    def test_generic_item_offers_use_observed_subtypes_and_exclude_accessories(self):
        clock = Item(id="clock", category="clock", description="green alarm clock", brand_model="Unknown",
                     material="plastic", frame_ref="frames/frame_0001.jpg", status="unpriced")
        query, keywords, branded = item_query(clock)
        self.assertEqual(query, "plastic alarm clock")
        self.assertFalse(branded)
        listing = Offer(14.99, "https://www.ebay.com/itm/123", " plastic alarm clock radio knob ", "new", True, "")
        self.assertEqual(item_match_reason(listing, keywords), "accessory_or_set")
        self.assertEqual(item_match_reason(listing._replace(title=" plastic alarm clock "), keywords), "comparable")
        self.assertEqual(item_match_reason(listing._replace(title=" plastic wall clock "), keywords),
                         "category_or_model_mismatch")
        router = clock.model_copy(update={"category": "network device", "description": "white wifi router"})
        query, keywords, _ = item_query(router)
        self.assertEqual(query, "wireless router")
        self.assertEqual(item_match_reason(listing._replace(title=" plastic router table "), keywords),
                         "category_or_model_mismatch")
        self.assertEqual(item_match_reason(listing._replace(title=" wireless wifi router "), keywords), "comparable")

    def wait_for(self, client, base, ready):
        for _ in range(100):
            state = client.get(base).json()
            if ready(state):
                return state
            time.sleep(.01)
        self.fail(state)

    def test_combined_sweep_and_sourced_packet(self):
        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory), SceneFixture(), CatalogFixture())) as client:
                run_id = client.post("/api/sweeps", json={"country": "GB"}).json()["id"]
                base = f"/api/sweeps/{run_id}"
                for query in ("width_cm=80", "scene=objects&paper=letter", "scene=floor&paper=letter",
                              "scene=wall&paper=letter"):
                    scanned = client.post(f"{base}/frames?scan=true&{query}", content=quality_frame(),
                                          headers={"Content-Type": "image/jpeg"})
                    self.assertTrue(scanned.json()["saved"], scanned.text)
                state = self.wait_for(client, base, lambda state: all(scene["status"] == "ready" for scene in state["scenes"])
                                      and state["rows"][0]["status"] == "ready")
                book = state["rows"][0]["books"][0]["id"]
                shelf, portrait = state["items"]
                self.assertEqual(portrait["status"], "needs_appraisal")
                self.assertEqual(shelf["dimensions_cm"]["w"], 107.9)
                geometry = f"{base}/geometry/floor/frame_0003"
                bad_geometry = client.post(geometry, json={"reference": REFERENCE[::-1], "surface": SURFACE})
                self.assertEqual(bad_geometry.status_code, 422)
                fixed_geometry = client.post(geometry, json={"reference": REFERENCE, "surface": SURFACE})
                self.assertEqual(fixed_geometry.status_code, 200, fixed_geometry.text)

                def offer(ref, kind, amount, listing, condition="New"):
                    return client.post(f"{base}/offers", json={"ref_id": ref, "kind": kind, "amount": amount,
                                       "url": f"https://example.com/{listing}", "condition": condition})

                self.assertEqual(offer(portrait["id"], "item-low", 25, "portrait").status_code, 409)
                self.assertEqual(offer(book, "used", 6, "used").status_code, 422)
                self.assertEqual(offer(book, "replacement", 13, "new").status_code, 200)
                self.assertEqual(offer(book, "used", 6, "used", "Very Good").status_code, 200)
                self.assertEqual(offer(shelf["id"], "item-low", 75, "shelf-low").status_code, 200)
                self.assertEqual(offer(shelf["id"], "item-high", 90, "shelf-high").status_code, 200)
                self.assertEqual(client.post(f"{base}/finish").status_code, 202)
                state = self.wait_for(client, base, lambda state: state["stage"] == "ready")
                self.assertTrue(state["summary_audio_ready"])
                run = f"/runs/{run_id}"
                packet = client.get(f"{run}/claim_packet.json").json()
                audio = client.get(f"{run}/summary.wav")
                self.assertEqual(audio.status_code, 200)
                self.assertEqual(audio.headers["content-type"], "audio/wav")
                with wave.open(io.BytesIO(audio.content)) as summary:
                    self.assertGreater(summary.getnframes(), summary.getframerate())
                telemetry = client.get(f"{run}/telemetry.json").json()
                readback = next(event for event in telemetry["events"] if event["stage"] == "summary_audio_ready")
                self.assertEqual(readback["book_count"], packet["totals"]["book_count"])
                self.assertEqual(readback["books_identified"], packet["totals"]["books_identified"])
                self.assertEqual(readback["item_count"], len(packet["items"]))
                self.assertAlmostEqual(packet["room"]["floor_area_m2"], 10.315, places=2)
                self.assertAlmostEqual(packet["room"]["height_m"], 2.654, places=2)
                self.assertIsNotNone(packet["room"]["shelved_wall_area_ft2"])
                self.assertEqual(packet["totals"]["books_replacement_cost"], 13)
                self.assertEqual(packet["totals"]["books_used_value"], 6)
                self.assertEqual(packet["books"][0]["used_value"]["currency"], "GBP")
                self.assertEqual(packet["totals"]["items_replacement_cost_low"], 75)
                self.assertEqual(packet["totals"]["items_replacement_cost_high"], 90)
                self.assertEqual(packet["items"][1]["replacement_cost"]["low"], 0)
                self.assertEqual(client.get(f"{run}/{packet['room']['frame_refs'][0]}").status_code, 200)
                self.assertIn("perspective-corrected", client.get(f"{run}/claim_report.html").text)
                diagnostic = client.get(f"{run}/diagnostics/frame_0003.json").json()
                self.assertIn("measurement", diagnostic)
                self.assertIn("manual_geometry", diagnostic)
                self.assertEqual(diagnostic["manual_geometry"]["reason"], "accepted")
                self.assertTrue(diagnostic["manual_geometry"]["side_lengths_m"])
                self.assertEqual(client.get(f"{run}/diagnostics/frame_0003_manual.jpg").status_code, 200)
                trace = f"{run}/vision/frame_0002/live"
                recorded = client.get(f"{trace}/request.json").json()
                self.assertIn("Capture kind: objects", recorded["prompt"])
                image = client.get(f"{run}/{recorded['image']['frame_ref']}").content
                self.assertEqual(hashlib.sha256(image).hexdigest(), recorded["image"]["sha256"])
                self.assertEqual(client.get(f"{trace}/response.json").json()["status"], "complete")
                self.assertEqual(client.get(f"{trace}/overlay.jpg").status_code, 200)
                self.assertIn("2 other items", client.get(f"{run}/debug.html").text)
                decisions = client.get(f"{run}/pricing.json").json()
                self.assertEqual(decisions["status"], "disabled")
                self.assertEqual(decisions["decisions"][book]["reason"], "hand_checked_offers")
                self.assertEqual(decisions["decisions"][book]["packet_offers"]["used_value"]["amount"], 6)
                self.assertEqual(telemetry["usage"]["gemini_calls"], 4)

    def test_rejected_scan_evidence_and_live_journal(self):
        canvas = np.full((480, 640), 100, dtype=np.uint8)
        encoded, jpeg = cv2.imencode(".jpg", canvas)
        self.assertTrue(encoded)
        headers = {"Content-Type": "image/jpeg"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with TestClient(create_app(root, SceneFixture(), CatalogFixture())) as client:
                run_id = client.post("/api/sweeps", json={}).json()["id"]
                base = f"/api/sweeps/{run_id}"
                self.assertIn(run_id, client.get("/debug").text)
                playback = {"event": "voice_finished", "cue": "items", "player": "media_element", "elapsed_ms": 1700}
                self.assertEqual(client.post(f"{base}/browser-events", json=playback).status_code, 204)
                client.post(f"{base}/frames", content=jpeg.tobytes(), headers=headers)
                capture = client.post(f"{base}/frames?scan=true&batch=4&sample=2&framing=wide", content=jpeg.tobytes(), headers=headers)
                self.assertFalse(capture.json()["saved"])
                self.assertEqual(capture.json()["quality_issues"], ["blur"])
                self.assertEqual(list((root / run_id / "frames").iterdir()), [])
                run = f"/runs/{run_id}"
                journal = [json.loads(line) for line in client.get(f"{run}/events.jsonl").text.splitlines()]
                self.assertEqual([event["stage"] for event in journal], ["sweep_started", "browser", "scan_rejected"])
                self.assertEqual(journal[1]["event"], "voice_finished")
                self.assertEqual(journal[1]["elapsed_ms"], 1700)
                self.assertEqual((journal[-1]["batch"], journal[-1]["sample"]), (4, 2))
                self.assertEqual(journal[-1]["framing"], "wide")
                self.assertEqual(journal[-1]["issues"], ["blur"])
                self.assertEqual(client.get(f"{run}/{journal[-1]['rejected_ref']}").content, jpeg.tobytes())
                self.assertIn("Rejected JPEG", client.get(f"{run}/debug.html").text)
                client.post(f"{base}/finish")
                self.wait_for(client, base, lambda state: state["stage"] == "ready")
                self.assertEqual(client.get(f"{run}/telemetry.json").json()["preview_quality"], {"checked": 1, "blur": 1})

    def test_marketplace_filters_conditions_currencies_and_bundles(self):
        base = {"title": "A book by An Author paperback", "condition": "Very Good",
                "link": "https://www.ebay.co.uk/itm/12345", "price": {"raw": "£6.99", "extracted": 6.99}}
        offers = listing_offers([
            base, {**base, "condition": ""}, {**base, "title": "A book bundle"},
            {**base, "price": {"raw": "$6.99", "extracted": 6.99}},
            {**base, "link": "https://www.ebay.com/itm/09876"}, {**base, "bids": {"count": 2}},
        ], "ebay.co.uk", "£")
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].binding, "paperback")
        self.assertFalse(offers[0].new)

    def test_pricing_trace_explains_failures_and_omits_provider_secret(self):
        def market_response(request):
            self.assertEqual(request.url.params["api_key"], "fixture-private-key")
            if "Other Work" in request.url.params["_nkw"]:
                return httpx.Response(429, json={"error": "fixture-private-key"})
            return httpx.Response(200, json={"organic_results": [
                {"title": "Fixture Title by Fixture Author Paperback", "condition": "New",
                 "link": "https://www.ebay.com/itm/123", "price": {"raw": "$12.50", "extracted": 12.50}},
                {"title": "Fixture Title by Another Author Paperback", "condition": "Good",
                 "link": "https://www.ebay.com/itm/456", "price": {"raw": "$4.99", "extracted": 4.99}},
                {"title": "Fixture Title by Fixture Author Paperback", "condition": "Good",
                 "link": "https://www.ebay.com/itm/789", "price": {"raw": "£4.99", "extracted": 4.99}},
            ]})

        books = [Book(id=f"book{index}", title=title, author="Fixture Author", status="identified", shelf="unit_1",
                      position=index, frame_ref="frames/frame_0001.jpg", spine_box=(0, 0, 10, 10))
                 for index, title in enumerate(("Fixture Title", "Other Work"), 1)]
        sweep = SweepInfo(id="test", captured_at="", device="test", country="US", currency="USD")
        client = httpx.AsyncClient(transport=httpx.MockTransport(market_response))
        with patch("app.pricing.httpx.AsyncClient", return_value=client):
            trace = asyncio.run(EbayPrices("fixture-private-key").enrich(sweep, books, []))
        self.assertEqual(books[0].replacement_cost.amount, 12.50)
        self.assertEqual(trace["decisions"]["book1"]["reason"], "one_offer")
        self.assertIn("author_mismatch", {result["reason"] for result in trace["decisions"]["book1"]["candidates"]})
        self.assertIn("wrong_or_unclear_currency",
                      {result["reason"] for result in trace["searches"]["Fixture Title Fixture Author book"]["candidates"]})
        self.assertEqual(trace["searches"]["Other Work Fixture Author book"]["http_status"], 429)
        self.assertNotIn("fixture-private-key", json.dumps(trace))

    def test_book_pricing_compares_markets_and_converts_only_missing_local_offers(self):
        def listing(domain, title, new, amount, identifier):
            symbol = "£" if domain == "ebay.co.uk" else "$"
            return {"title": title, "condition": "New" if new else "Very Good",
                    "link": f"https://www.{domain}/itm/{identifier}",
                    "price": {"raw": f"{symbol}{amount:.2f}", "extracted": amount}}

        def market_response(request):
            if request.url.host == "api.frankfurter.dev":
                self.assertEqual(request.url.path, "/v2/providers/ecb/rate/gbp/usd")
                return httpx.Response(200, json={"base": "GBP", "quote": "USD", "rate": 1.3, "date": "2025-01-02"})
            query = request.url.params["_nkw"]
            self.assertEqual(request.url.params["LH_PrefLoc"], "1")
            book_title = "Fixture Title" if "Fixture Title" in query else "Other Work"
            domain = request.url.params["ebay_domain"]
            if domain == "ebay.com":
                if book_title == "Other Work":
                    return httpx.Response(403)
                return httpx.Response(200, json={"organic_results": [
                    listing(domain, f"{book_title} by Fixture Author Paperback", True, 12, 1),
                    listing(domain, f"{book_title} by Fixture Author Hardcover", False, 5, 2),
                ]})
            return httpx.Response(200, json={"organic_results": [
                listing(domain, f"{book_title} by Author, Fixture Paperback", True, 10, 3),
                listing(domain, f"{book_title} by Fixture Author Hardcover", False, 4, 4),
                listing(domain, f"{book_title} by Fixture Author Paperback", False, 8, 5),
            ]})

        info = SweepInfo(id="test", captured_at="", device="test", country="US", currency="USD")
        books = [Book(id=f"book{index}", title=title, author="Fixture Author", status="identified", shelf="unit_1",
                      position=index, frame_ref="frames/frame_0001.jpg", spine_box=(0, 0, 10, 10))
                 for index, title in enumerate(("Fixture Title", "Other Work"), 1)]
        client = httpx.AsyncClient(transport=httpx.MockTransport(market_response))
        with patch("app.pricing.httpx.AsyncClient", return_value=client):
            trace = asyncio.run(EbayPrices("fixture-private-key").enrich(info, books, []))
        self.assertEqual(books[0].replacement_cost.amount, 12)
        self.assertFalse(books[0].replacement_cost.converted)
        self.assertEqual(books[0].used_value.amount, 10.40)
        self.assertTrue(books[0].used_value.converted)
        self.assertEqual(books[0].used_value.conversion.original_currency, "GBP")
        self.assertEqual(books[0].used_value.conversion.original_amount, 8)
        self.assertFalse(books[1].used_value.url)
        self.assertFalse(books[1].replacement_cost.url)
        comparison = trace["market_comparison"]["books"]
        self.assertEqual(len(comparison), 2)
        self.assertEqual(comparison[0]["second_market"]["used_value"]["currency"], "GBP")
        self.assertFalse(comparison[0]["second_market"]["used_value"]["converted"])
        self.assertNotIn("used_value", comparison[0]["local"])
        self.assertEqual(trace["search_requests"], 4)
        report = render_report(build_packet(info, books, []), trace)
        self.assertIn("Converted from GBP 8.00", report)
        self.assertIn("Book price comparison", report)
