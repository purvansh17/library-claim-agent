# Library Contents Claim Agent

The prototype captures shelf rows in one browser session, reads book spines with Gemini, verifies works with Open Library, and exports a claim packet with saved frames and a review queue. The capture-to-packet workflow has run on a desktop browser and on iPhone Safari over local HTTPS.

The recorded iPhone sweep logged 22 book entries across three rows. A manual count found 21 books, with an extra detected book back. Eleven titles were identified. No spine dimensions passed calibration, and room area was not measured. The priced packet includes an incorrect pillow-cover listing in the plush range, which needs review. [Assignment comparison and recording plan](ROADMAP.md#scored-acceptance-checks)

## Run locally

Use Python 3.12 and a Gemini API key. In the project directory, run:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Set `GEMINI_API_KEY` in the git-ignored `.env` file. The phone pilot used `GEMINI_VISION_MODEL=gemini-3.1-flash-lite` on the free tier. Start the desktop app with:

```sh
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://localhost:8000` and allow camera access.

### Run on a phone

Connect the Mac and phone to the same Wi-Fi. Serve the app on the Mac's Wi-Fi address with a TLS certificate that covers that address and is trusted by the phone. On the Mac used for the pilot, the Wi-Fi interface was `en0`.

```sh
LAN_IP="$(ipconfig getifaddr en0)"
TLS_CERT="/path/to/lan-certificate.pem"
TLS_KEY="/path/to/lan-private-key.pem"
python -m uvicorn app.main:app --host "$LAN_IP" --port 8443 \
  --ssl-certfile "$TLS_CERT" --ssl-keyfile "$TLS_KEY"
```

Open the HTTPS address on the phone and grant camera access when starting a sweep. For an iPhone using a manually installed local CA, enable trust for it in **Settings → General → About → Certificate Trust Settings**. Tap **Test voice** to check the app's prerecorded prompts. Use **Correct this row** for typed commands, keyboard dictation, or browser speech recognition when available. [Apple’s certificate trust instructions](https://support.apple.com/en-us/102390)

### Capture a room

1. Select the claim market and tap **Start sweep**. The voice greeting confirms the selected country and currency and explains how to capture the room in one pass.
2. Hold the phone upright and use **Wide (16:9)** for a shelf row. The saved photo matches the wide preview. Step back if either inside edge is outside the frame. Select the unit and row numbers and enter the measured **Inside width (cm)** for spine dimensions. Keep the spines and edges in roughly the same plane. Choose **Full frame** when you need more of the image above and below the shelf.
3. Tap **Scan row** once. The status below the buttons shows that the app is checking the image. Hold still while it samples automatically for up to a few seconds. Once **Photo saved** appears, you can move to the next view while recognition runs. Spine height × thickness appears below each title in **Live inventory** and in the report’s **Books** table. If calibration fails, the row explains why. Keep the same unit and row numbers for a deliberate recapture. Use **Speak** or the correction field to correct the inventory. “Skip that shelf” skips all rows in the selected shelving unit.
4. Select **Non-book items** under **Capture**. Scan a group of visible items. Increment **Object zone** for a distinct group. A recapture of a zone replaces that zone's items. For optional width and height, place the selected paper size flush with a visible rectangular face. The app records unknown depth for review. Confirm artwork as a print only when known.
5. Select **Floor** and then **Wall** during the same sweep. These modes default to **Full frame**. In each view, show all four corners of a rectangular surface and a flat US Letter or A4 sheet on that surface. Use a high-contrast background and orient the short edge toward the top of the image. Select the matching size. If automatic corner detection fails, tap **Mark corners** and select the paper corners and then the surface corners on the saved image. The app estimates gross wall area from the floor perimeter and measured height. Automatic shelving-covered area refers to the captured wall.
6. With automatic pricing enabled, the app looks up offers after **End sweep**. Use **Add offer** for an individual hand-checked offer if needed. Book replacement and used offers are separate. An item range takes a low and a high offer from distinct listings.
7. Tap **End sweep**. When the claim packet is ready, the app reads back the book count, identified titles, and non-book item count. Use **Play summary** to hear it again. The packet, report, readback audio, telemetry, and referenced frames are saved under `runs/<sweep_id>/`.

For an iPhone demo, press and hold **Screen Recording** in Control Center and turn on **Microphone**. Record a short **Test voice** check and play it back in Photos before recording the sweep. [Apple’s screen-recording instructions](https://support.apple.com/en-us/guide/iphone/iph52f6e1987/ios)

### Enable automatic prices

SerpApi returns structured eBay search results. The free plan lists 250 searches per month and 50 per hour. Copy the SerpApi account key to `SERPAPI_API_KEY` in the local `.env` file and restart the app. [Get the SerpApi key](https://serpapi.com/manage-api-key) · [Plan limits](https://serpapi.com/pricing)

For test sweeps, set `SERPAPI_ENABLED=false` in `.env` and restart. This pauses both automatic pricing and pricing replays while keeping the saved key available for the account check. Set it back to `true` and restart to restore pricing.

After **End sweep**, the app searches domestic fixed-price listings in the selected US or UK market. It uses comparable print offers with a matching title, author, binding, and known condition. New and used offers share a binding. Automatic non-book estimates require at least two matching new listings and report a range. Verify item listings against the photo, since text matching can still select the wrong product. Values are asking prices before shipping and tax. [SerpApi eBay Search API](https://serpapi.com/ebay-search-api)

The report compares up to ten distinct works in both markets. When a successful local search yields no comparable offer for a book's price field, the app can convert a comparable offer from the second market. It records the original amount, currency, source listing, and dated ECB exchange rate, and marks the result **Converted**. An unsuccessful search or exchange-rate lookup leaves the affected field for review. [Frankfurter exchange rates](https://frankfurter.dev/)

Price an existing capture without scanning it again. The replay saves a separate report, packet, and pricing trace alongside the original run.

```sh
python -m scripts.price_saved_run --check-account
python -m scripts.price_saved_run runs/<sweep-id>
```

The account check uses no search credits. Use `--local-only` on a replay to skip foreign searches and conversion. [SerpApi account API](https://serpapi.com/account-api)

A live free-plan replay of the 17-spine phone sweep returned sourced new and used asking prices for all eight identified works. It included two converted offers and five complete US/UK price pairs for the sampled works. The original capture report and packet are preserved. Independent price checks for the assignment are still pending.

### Review a run

Open **Debug this run** after starting a sweep to see its timeline and evidence. **Run logs** on the start screen lists previous sweeps. **Inspect scan** opens an individual Gemini trace. Older runs appear with their original saved evidence and recorded telemetry.

| Artifact | Contents |
| --- | --- |
| `run.json` and `events.jsonl` | Device, market, configured model, and time-ordered events as the sweep runs. Includes explicit scan attempts, quality scores, recaptures, playback events, corrections, and export status. |
| `frames/` and `rejected/` | Original JPEGs from accepted scans and explicit Scan taps rejected by the quality gate. Preview checks contribute aggregate counts. |
| `vision/frame_XXXX/live/` | Original image reference and hash, exact prompt and schema, raw Gemini response, errors, parsed observations, timings, and token counts. Includes spine crops and overlays for shelf, object, and room scans. |
| `diagnostics/frame_XXXX.json` | Per-spine Open Library query, cache and HTTP details, candidates and decision, and calibration outcomes. For scene scans it contains scale, projection, rejection reasons, and measurement details. Manual corner edits preserve the model output and have their own overlay. |
| `pricing.json` | Market, automatic pricing status, provider search parameters with credentials excluded, response status and timing, candidate rejection reasons, and final offers. Also records prices entered by hand. |
| `summary.wav` | Spoken readback generated from the final packet counts. |
| `telemetry.json` | Finalization time, preview quality counts, model tokens, catalog calls and cache hits, and marketplace search attempts. Billed cost is unavailable from these traces. |

To debug a missing title, compare the spine crop to Gemini's text, then look up the same `observation_index` in the catalog decision. For an implausible dimension, compare the overlay to the actual shelf edges or paper corners and check the calibration reason. For a blank price, check the pricing status and the line's candidate decisions. Use independent counts and measurements to evaluate accuracy.

Scan samples from one button tap share a `batch` number. Voice events distinguish media playback start, completion, failure, and interruption. Use **Test voice** on the iPhone to confirm audio is audible through its selected output.

To build a standalone index from saved shelf evidence, run `python -m scripts.backfill_vision` and open `runs/vision_index.html`. Use `--replay` to send older shelf JPEGs through Gemini again. Replay traces identify the new inference and preserve the original evidence.

Object zones are manually separated and may duplicate items if they overlap. Room capture assumes a rectangular floor and uniform ceiling height. The report marks unavailable information, and continuous voice input and full-room accuracy still need verification.

## Verification

```sh
python -m unittest discover -s tests -v
```

The automated flow checks calibration math, recaptures, corrections, pricing decisions, evidence links, and diagnostics using controlled responses. In a shelf-image benchmark displayed on a laptop, normalizing `&` and `and` against frozen catalog candidates improved correct matches from 15 to 17 out of 22. A later iPhone capture of the same image accepted 21 titles. The latest physical scan submitted a 61.5 cm shelf width and Gemini returned edges at the photo borders. The export withheld spine measurements and retained the 17 book entries. [Pilot evidence and title failures](AGENT_SPEC.md#pilot-evidence)

The scored evaluation requires an enclosed room with at least 60 books across two shelving units and at least eight non-book items. See the roadmap for ground-truth collection and the acceptance checks. [Evaluation plan](ROADMAP.md#scored-acceptance-checks)

## Reference app

Ran the reference server at commit `e1b69da` and checked its UI, health, session creation, and packet endpoints. A live reference conversation still needs verification. Kept the interaction pattern of spoken guidance, camera evidence, and a claim file that builds during the session. Changed its claims intake into a shelf-row capture, work verification, and measurement flow. Dropped policy lookup, loss classification, and claim sketches. [Insurance Claim Live Agent Team](https://github.com/Shubhamsaboo/awesome-llm-apps/tree/e1b69da/voice_ai_agents/insurance_claim_live_agent_team)
