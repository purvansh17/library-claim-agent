# Library Contents Claim Agent

The Cozmo assignment PDF defines the required behavior, output fields, pass bars, and six submission deliverables. This spec records the current implementation and the pilot evidence. The roadmap gives the sequence of remaining work and its acceptance checks. [Completion roadmap](ROADMAP.md)

## Current prototype

- The reference server's local endpoints were smoke-tested. The README records which interaction patterns the prototype adopted.
- A single browser camera session handles frame-quality prompts and live inventory. The claimant explicitly scans each full shelf row. A successful recapture of the same unit and row replaces the inventory for that row. Identical titles at different positions count as separate copies. Desktop and iPhone Safari capture and export have been exercised with real frames.
- Gemini reads each saved JPEG and returns spine boxes, visible text, orientation, and shelf coverage. The phone pilot uses Gemini 3.1 Flash-Lite. Python counts the spine boxes. Open Library supplies work candidates, and the matcher checks title similarity, author compatibility, and close alternatives. Edition and ISBN require supporting evidence.
- The calibration code computes pixels per centimeter from the shelf edges detected in the image and the user-entered inside width. It divides each spine box's pixel dimensions by that scale, with the axes swapped for horizontal books. This assumes a near-frontal image and a shared plane. It rejects frame-border edges and summed thickness substantially above the measured width. A tilted spine's box can still overstate thickness. Valid dimensions appear during catalog lookup and after it. The live row explains unavailable calibration, and the report records it for review.
- The same capture session can submit object zones, one floor view, and one wall view. Gemini returns visible item attributes and corner coordinates. A homography maps the known paper rectangle into metres. Python checks the resulting quadrilaterals and derives floor area, gross wall area for a rectangular room, and shelving-covered area on the captured wall. Calibrated item faces yield width and height. Missing depth is reviewed.
- With a SerpApi key, the finalizer searches domestic fixed-price eBay listings for new and used print comparables and new non-book replacements. It compares up to ten distinct works across US and UK and can convert a comparable foreign book offer if a successful local search found no equivalent offer. Each saved price stores the listing, retrieval date, currency, and valuation method. Conversion also records the original price and the dated ECB rate. The app accepts hand-checked offers and routes artwork and above-threshold books to appraisal.
- The app uses a media element to play prerecorded prompts for shelf, item, and room capture. A Scan tap waits briefly for an acceptable frame. The app shows spines before catalog verification finishes and updates them as titles resolve. The correction field supports typing or keyboard dictation, and **Speak** uses browser recognition where available. Recent iPhone logs show media playback start and completion. Audible playback in the demo recording and spoken interruptions still need verification.
- Each sweep saves a packet, HTML report, evidence frames, and telemetry. The event log starts with capture and records explicit scan attempts, correction actions, playback, and export. Gemini traces include requests, responses, overlays, and shelf crops. Frame diagnostics preserve Open Library decisions and geometric inputs. The pricing trace records search outcomes and candidate decisions with credentials excluded. Open **Debug this run** for the full timeline and links to each artifact. [Run debug guide](README.md#review-a-run)

## Pilot evidence

The run IDs below refer to local artifacts under the git-ignored `runs/` directory. These captures establish the current behavior ahead of a scored evaluation.

The recorded final sweep `f9c275e7-45f7-4415-8f81-9bf9600d7556` logged 22 book entries against a manual count of 21 across three rows. Eleven titles were identified. All spine dimensions and room areas were unavailable. Its 25 SerpApi searches returned sourced offers, but the plush range includes a pillow-cover listing. Capture took 187 seconds and finalization 2.006 seconds. Ground-truth titles, physical measurements and independent price checks are incomplete.

| Capture | Detections | Accepted titles | Finding |
| --- | ---: | ---: | --- |
| Latest physical iPhone rehearsal (`02c42aaf-8927-49b6-a594-183a1ff56cbc`) | 19 | 10 | The retained rows had 19 legible spines by visual audit. All accepted titles matched. Shelf edges failed calibration. A paper close-up lacked floor boundaries. The guitar replaced the earlier slides in the same object zone. |
| Physical iPhone shelf rehearsal (`31d9fd45-8849-419b-8982-1921f5625627`) | 17 | 7 | 61.5 cm entered. Gemini put both inside edges at the image borders, so zero dimensions were reported. The packet had no prices or room estimates. |
| Physical shelf and items rehearsal (`d4901fcb-860b-4efd-963b-abc9160f9391`) | 17 | 8 | No shelf width entered. Two object scans returned five items in the packet. All lacked dimensions and sourced prices. |
| First iPhone sweep, two rows (`b862630a-bf4c-460d-abb2-d976cd21311c`) | 30 | 8 | The saved photos show roughly 32 books on visual review. Both rows lacked usable calibration. |
| Diagnostic replay of the first iPhone sweep's second frame (`b9943141-55b7-4e67-9fca-6a6d4bb503f5`) | 17 | 9 | The original pass on this frame produced 16 boxes and 8 matches. The replay exposed catalog ambiguity for *The Age of Innocence* and *Rich Dad, Poor Dad*. |
| Phone row with known inside width (`15f8e653-4fde-42cf-9fe7-b88d1c704df7`) | 17 | 7 | Gemini placed the shelf edges at the image borders. With 68.58 cm entered, summed thickness reached 126.5 cm. Tilted and overlapping boxes can inflate the estimate. |
| Original shelf-image benchmark (`61506bd3-c67c-46eb-a87d-2f53b182fa17`) | 22 | 15 | The count matched a visual count of the photo. Both edges were detected and no measured inside width was provided. |
| Latest iPhone image benchmark (`f78ac454-8664-436a-8078-39661d19923a`) | 22 | 21 | The phone photographed the same shelf photo on a laptop screen. *The Ex Vows* remained unresolved. No scale was entered. |

An earlier phone sweep lasted 292 s and finalized about 0.02 s after End sweep. It used seven Gemini calls and zero SerpApi searches. The earlier physical sweeps lasted 57 s and 193 s. Both finalized 0.013 s after End sweep. The 57 s run spent 4.051 s on Gemini vision and 5.497 s on catalog lookup with 15 cache hits and two requests. The preceding run spent 22.798 s on catalog lookup with no cache hits. Five unresolved spine entries in the 57 s run had competing catalog candidates. Physical title accuracy and dimensions still need ground truth.

A live pricing replay of the shelf-and-items rehearsal produced new and used offers for all eight identified books with 21 marketplace requests. Two offers were converted from GBP to USD. Five of the eight works had both types of offer in each local market. The replay keeps the original capture evidence and outputs intact. It supplies pricing coverage evidence while the independent price-accuracy sample remains open.

The later shelf-image benchmark lasted 83 s. Vision took 5.624 s, catalog verification took 23.294 s, and finalization took 0.009 s. See `telemetry.json` for timing and `diagnostics/frame_0001.json` in the original image run for the title findings below.

- **Title normalization.** The matcher now treats `&` and `and` as equivalent in titles. On the same 22 saved spine observations and catalog candidates, accepted matches rose from 15 to 17. *Love & Other Disasters* and *Ander & Santi Were Here* both scored 1.00 after the fix. The controlled comparison uses the saved inputs from the original run.
- **Spine transcription.** Gemini returned the author as the title for *Just for the Summer*. It combined the author and title in one field for *Yours Truly*, *Roomies*, and *Act Like It*.
- **Catalog retrieval.** Gemini transcribed *The Ex Vows* and Jessica Joyce correctly. Open Library returned an unrelated work, which the matcher rejected.
- **Catalog ambiguity on the earlier replay.** An exact match for *Rich Dad, Poor Dad* was blocked by the score gap to *Rich Dad, Poor Dad 2*. *The Age of Innocence* had top-scoring entries with different contributor lists.

## Constraints for the remaining implementation

- Retain the required keys in `app/schemas.py`. Keep identification, valuation, and measurement as testable stages. Record a review reason when the evidence cannot support a value.
- The recent packets contain the requested field names and resolvable book/item frame references. Unknown numeric values still use zero in several fields. The item status `unpriced` extends the brief's listed values. The review queue and report explain where evidence is missing.
- Validate an entire physical room against ground truth before making accuracy claims. Remaining work includes physical edition/ISBN resolution, live valuation coverage and the ten-book comparison against checked listings, object deduplication and depth, and irregular room geometry with shelving coverage across all walls.
- Use the pilot traces for regression checks and log all missing results in the scored run. Track the next experiment, pass bars, and delivery checklist in one place. [Completion roadmap](ROADMAP.md)
